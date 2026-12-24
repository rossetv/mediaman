/* Watch: the storage meter and its panel, for admins. Titles are evicted only when a disk needs
 * room, so the panel says what is available (the free space above what each disk keeps free, plus
 * what is reclaimable), what would go first, and what went. Solid is what stays, hatched is
 * reclaimable and an outline is free, on every bar. Needs watch/core.js, watch/address.js and
 * watch/keep.js; the way to All titles, watch/library.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var byId = core.byId;
  var el = core.el;
  var toArray = core.toArray;
  var MM = window.MM;

  var root = byId('space');
  if (!root) return;
  var panel = root.querySelector('.space__panel');
  var TABS = toArray(root.querySelectorAll('[data-space-tab]')).map(function (t) { return t.getAttribute('data-space-tab'); });
  var panes = {};
  TABS.forEach(function (k) { panes[k] = byId('space-' + k); });
  var foot = root.querySelector('.space__foot');
  var rule = byId('space-rule');
  var ink = root.querySelector('.space__ink');
  var live = byId('space-live');

  var KINDS = {
    movie: { name: 'Movies', unit: 'film', list: 'movies', cls: 'space-c--movies' },
    tv: { name: 'TV Shows', unit: 'show', list: 'tv', cls: 'space-c--tv' },
    anime: { name: 'Anime', unit: 'show', list: 'anime', cls: 'space-c--anime' },
    other: { name: 'Other', cls: 'space-c--other' }
  };
  var ORDER = ['movie', 'tv', 'anime', 'other'];
  var LISTED = ['movie', 'tv', 'anime'];
  var KIND_WORD = { movie: 'Movie', tv: 'TV', anime: 'Anime' };
  var WHY = {
    none_found: 'No copy found', hand_picked: 'Hand-picked copy', error: 'Couldn’t check',
    later_season_stays: 'A later season stays', hardlinked: 'Hardlinked: removing it frees no space',
    shared_file: 'Another title uses its files',
    unchecked: 'Not checked yet', not_tracked: 'Can’t be downloaded again',
    downloading: 'Downloading', queue_unreadable: 'Couldn’t check downloads',
    unreadable: 'Can’t be read', dates_unread: 'Dates can’t be read', cannot_delete: 'mediaman can’t delete its files', outside_folders: 'In a folder mediaman may not delete from',
    // A copy check saved before an upgrade can still say this, until it is checked again.
    not_in_arr: 'Can’t be downloaded again'
  };
  var SHOW = 5; // rows of each disk's line
  var HEAVIEST = 8;
  var INK_W = 100; // the width the tab's pill is scaled from
  var LIVE_MS = 2000; // how often to ask while room is made or a title comes back
  var IDLE_MS = 15000; // and otherwise, while the panel is open
  var AGAIN_MS = [2000, 5000, 15000, 60000]; // while the meter has no figures, or newer ones are read
  var DONE_MS = 150; // keeps and deletes that end within this of each other ask for the figures once
  var ASK_MS = 5000; // how long the question before a delete may take to be read
  var AGAIN_FAST_MS = 5 * 60 * 1000; // how long a title asked for again is asked after often: one may never come
  var PLAY_MS = 1300; // from Ready to Play
  var LEAVE_MS = 1400; // from Play to the row leaving the Evicted list

  var stats = null;
  var recl = null; // the reclaimable line, once loaded
  var evicted = null; // what went in the last 7 days
  var failed = {}; // what could not be loaded and is not known from before
  var heavy = {}; // by kind: { state: 'loading' | 'ok' | 'failed', items, titles }
  var heavyGen = 0;
  var parts = {}; // the open kind's heaviest that stay, and that are reclaimable: { stays, room }
  var undone = {}; // kind: an id of each title a delete did not finish, listed however small it is now
  var partGen = 0;

  var isOpen = false;
  var tab = 'storage';
  var opener = null;
  var drill = null; // the kind the Storage tab has open, if any
  var pinned = ''; // the part a tap lit: stays or free; in a kind, the part its titles are cut to
  var told = {}; // notices of the panel's own, by key: an answer to a press, or the end of making room
  var making = {}; // the last making-room notice seen, by its key
  var again = {}; // the evicted rows on their way back, by id
  var newCount = 0; // evictions come since the Evicted tab was last looked at
  var knownEvicted = null; // the evicted rows' ids already seen
  var pollTimer = null;
  var asks = 0; // asks in a row that did not bring the newest figures

  /* ── Small things ── */

  function add(node) {
    for (var i = 1; i < arguments.length; i++) if (arguments[i]) node.append(arguments[i]);
    return node;
  }

  function text(s) { return document.createTextNode(s); }

  function button(cls, label, fn) {
    var b = el('button', cls);
    b.type = 'button';
    if (label) b.append(el('span', '', label));
    if (fn) b.addEventListener('click', fn);
    return b;
  }

  var plural = core.plural;
  var GIB = 1024 * 1024 * 1024;

  /* "1.17 TB", "58.4 TB", "201 TB", "445 GB", "20.5 GB": three figures at most, as the meter's
     template writes them. */
  function fig(v) { return v >= 100 ? String(Math.round(v)) : v.toFixed(v >= 10 ? 1 : 2).replace(/\.?0+$/, ''); }
  /* The unit *n* is written in. */
  function unitOf(n) {
    var gb = (n || 0) / GIB;
    var tb = gb / 1024;
    if (tb >= 1000) return { name: 'PB', div: GIB * 1048576 };
    if (gb >= 1000) return { name: 'TB', div: GIB * 1024 };
    return { name: 'GB', div: GIB };
  }
  function size(n) {
    var gb = (n || 0) / GIB;
    var tb = gb / 1024;
    if (tb >= 1000) return fig(tb / 1024) + '\u00a0PB';
    if (gb >= 1000) return fig(tb) + '\u00a0TB';
    if (gb >= 100) return Math.round(gb) + '\u00a0GB';
    var r = Math.round(gb * 10) / 10;
    return n > 0 && !r ? '<0.1\u00a0GB' : r + '\u00a0GB';
  }

  /* The bytes a written size stands for, so a part can be taken off the total as it reads. */
  function shownBytes(t) {
    var m = /^([\d.]+)\s(GB|TB|PB)/.exec(t);
    return m ? parseFloat(m[1]) * { GB: GIB, TB: GIB * 1024, PB: GIB * 1048576 }[m[2]] : 0;
  }

  /* The line's parts. A part with a chip of its own reads as the chip does (size). A part with
     none is written in the total's unit and precision (fit), so the line adds up as printed;
     it is never below nothing, and one under 1 of that unit keeps its own. */
  function frame(total) {
    var u = unitOf(total);
    var v = total / u.div;
    var k = v >= 100 ? 1 : u.name === 'GB' || v >= 10 ? 10 : 100;
    return { u: u, k: k, whole: Math.round(total / u.div * k) / k };
  }

  function fit(f, units, bytes) {
    var n = Math.max(0, Math.round(units * f.k) / f.k);
    return nb(n >= 1 || (n > 0 && f.u.name === 'GB') ? n + ' ' + f.u.name : size(bytes));
  }

  /* A size that never breaks across lines. */
  function nb(s) { return s.replace(/ /g, ' '); }

  /* "Dockside · Season 2" keeps "Season 2" whole and never starts a line with its dot. */
  function nbTitle(s) { return String(s).replace(/ · Season (\d+)/g, ' · Season $1'); }

  function showOf(s) { return String(s).replace(/ · Season \d+$/, ''); }

  var DAY = 86400000;

  function daysSince(iso) { return Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / DAY)); }

  /* "yesterday", "3 weeks ago", "14 months ago", "2 years ago". */
  function ago(iso) {
    var d = daysSince(iso);
    if (d < 1) return 'today';
    if (d === 1) return 'yesterday';
    if (d < 7) return d + '\u00a0days ago';
    if (d < 14) return 'last week';
    if (d < 61) return Math.round(d / 7) + '\u00a0weeks ago';
    var months = Math.round(d / 30.44);
    if (months < 24) return months + '\u00a0months ago';
    return Math.floor(d / 365.25) + '\u00a0years ago';
  }

  function sameDay(a, b) { return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate(); }

  function clock(d) { return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2); }

  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

  /* When a group of evictions happened: "Just now", "Today, 04:40", "Yesterday", "3 days ago", "8 December". */
  function whenOf(iso) {
    var at = new Date(iso);
    var now = new Date();
    if (now - at < 10 * 60000) return 'Just now';
    if (sameDay(at, now)) return 'Today, ' + clock(at);
    var y = new Date(now.getTime() - DAY);
    if (sameDay(at, y)) return 'Yesterday';
    var days = Math.round((new Date(now.toDateString()) - new Date(at.toDateString())) / DAY);
    if (days < 4) return days + ' days ago';
    return at.getDate() + '\u00a0' + MONTHS[at.getMonth()];
  }

  /* "today at 04:40", "yesterday at 21:10", "on 8 December". */
  function atOf(iso) {
    var at = new Date(iso);
    var now = new Date();
    if (sameDay(at, now)) return 'today at ' + clock(at);
    if (sameDay(at, new Date(now.getTime() - DAY))) return 'yesterday at ' + clock(at);
    return 'on ' + at.getDate() + '\u00a0' + MONTHS[at.getMonth()];
  }

  function poster(url, item) {
    var src = core.safePath(url);
    var box = core.standIn(el('span', 'space-mini'), item, src);
    if (!src) return box;
    var img = el('img');
    img.alt = '';
    img.loading = 'lazy';
    img.setAttribute('data-broken-on-error', '');
    // Drawn at most 44 px wide: the narrowest width the poster route serves.
    img.src = core.posterAt(src, 100);
    box.append(img);
    return box;
  }

  function titleLink(node, ref, title) {
    if (!ref) return node;
    watch.address.name(ref, title);
    node.setAttribute('href', watch.address.path('/#title=' + encodeURIComponent(ref)));
    node.setAttribute('data-title-ref', ref);
    node.setAttribute('data-title', title);
    return node;
  }

  function reduce() { return core.reduceMotion(); }

  function anim(node, frames, ms, opts) {
    if (reduce() || !node || !node.animate) return null;
    return node.animate(frames, Object.assign({ duration: ms, easing: core.token('--ease-out', 'ease-out') }, opts || {}));
  }

  function fast() { return core.tokenMs('--dur-fast', 150); }
  function dur() { return core.tokenMs('--dur', 200); }
  function slow() { return core.tokenMs('--dur-slow', 250); }

  function after(a, fn) {
    if (a) a.onfinish = a.oncancel = fn; else fn();
  }

  /* Words that change in place: the old drop out fast as the new roll in together, so there is never
     an empty moment and never two sets legible over each other. *words* is a string or a node. */
  function say(node, words) {
    if (!node) return;
    var want = typeof words === 'string' ? words : words.textContent;
    if (node.__said === want) return;
    var had = node.__said !== undefined && node.textContent.trim() !== '';
    node.__said = want;
    var fresh = typeof words === 'string' ? text(words) : words;
    if (!had || reduce() || !node.animate || !node.isConnected) {
      node.textContent = '';
      node.append(fresh);
      return;
    }
    var before = node.getBoundingClientRect();
    var ghost = el('span', 'space-ghost');
    ghost.setAttribute('aria-hidden', 'true');
    toArray(node.childNodes).forEach(function (c) { if (!c.classList || !c.classList.contains('space-ghost')) ghost.append(c); else c.remove(); });
    var inner = el('span', 'space-in');
    inner.append(fresh);
    node.textContent = '';
    node.append(inner);
    if (getComputedStyle(node).position === 'static') node.style.position = 'relative';
    var now = node.getBoundingClientRect();
    Object.assign(ghost.style, { left: before.left - now.left + 'px', top: before.top - now.top + 'px' });
    node.append(ghost);
    anim(inner, [{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], dur() * 0.8, { easing: 'linear', fill: 'backwards' });
    after(anim(ghost, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-4px)' }], dur() * 0.8, { easing: 'ease-out', fill: 'forwards' }), function () { ghost.remove(); });
  }

  /* Words that change as one subject gives way to another: the old travel up out of a clip one line
     tall as the new come up into it, one above the other, so they are never in the same pixels. */
  function roll(node, words) {
    if (!node) return;
    var want = typeof words === 'string' ? words : words.textContent;
    // What it says now is what it shows, or what it is rolling to; never a remembered string a
    // count has since written over.
    var rolling = !!node.__rollEnd && !!node.firstElementChild && node.firstElementChild.classList.contains('space-roll');
    if ((rolling ? node.__rollTo : node.textContent) === want) return;
    if (node.__rollEnd) node.__rollEnd();
    var had = node.textContent.trim() !== '';
    node.__said = want;
    node.__rollTo = want;
    var fresh = typeof words === 'string' ? text(words) : words;
    if (!had || reduce() || !node.animate || !node.isConnected) {
      node.textContent = '';
      node.append(fresh);
      return;
    }
    var h0 = node.getBoundingClientRect().height;
    var wrap = el('span', 'space-roll');
    var track = el('span', 'space-roll__track');
    var out = el('span', 'space-roll__line');
    var inn = el('span', 'space-roll__line');
    out.setAttribute('aria-hidden', 'true');
    toArray(node.childNodes).forEach(function (c) { out.append(c); });
    inn.append(fresh);
    add(wrap, add(track, out, inn));
    node.append(wrap);
    wrap.style.height = h0 + 'px';
    var h1 = inn.getBoundingClientRect().height;
    var up = out.getBoundingClientRect().height;
    var opts = { duration: dur(), easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' };
    var runs = [track.animate([{ transform: 'none' }, { transform: 'translateY(' + -up + 'px)' }], opts)];
    if (h1 !== h0) runs.push(wrap.animate([{ height: h0 + 'px' }, { height: h1 + 'px' }], opts));
    var left = runs.length;
    function end() {
      node.__rollEnd = null;
      node.__rollTo = null;
      runs.forEach(function (r) { r.cancel(); });
      if (wrap.parentNode !== node) return;
      node.textContent = '';
      toArray(inn.childNodes).forEach(function (c) { node.append(c); });
    }
    node.__rollEnd = end;
    runs.forEach(function (r) { r.onfinish = function () { if (--left === 0 && node.__rollEnd === end) end(); }; });
  }

  /* *swap*: a new subject, so the words roll; else they change where they stand. */
  function put(node, words, swap) {
    if (swap) { roll(node, words); return; }
    if (node.__rollEnd) node.__rollEnd();
    node.textContent = words;
    node.__said = words;
  }

  /* A size that counts from what it said to *bytes*. */
  function countTo(node, bytes) {
    if (!node) return;
    var from = node.__bytes;
    node.__bytes = bytes;
    if (node.__run) cancelAnimationFrame(node.__run);
    if (from === undefined || from === bytes || reduce()) { node.textContent = size(bytes); return; }
    var t0 = performance.now();
    var ms = 700;
    var u = unitOf(bytes);
    var two = u.name !== 'GB' && /\.\d\d\s/.test(size(bytes));
    // Where size() moves up to this unit.
    var floor = (u.name === 'PB' ? 1000 * 1024 : 1000) * GIB;
    (function step(now) {
      var k = Math.min(1, (now - t0) / ms);
      var v = from + (bytes - from) * (1 - Math.pow(1 - k, 3));
      // A figure that ends with two decimals keeps two while it runs, so it does not twitch.
      node.textContent = k >= 1 ? size(bytes) : two && v >= floor ? (v / u.div).toFixed(2) + '\u00a0' + u.name : (v > 0 && !Math.round(v / GIB * 10) ? '0\u00a0GB' : size(v));
      node.__run = k < 1 ? requestAnimationFrame(step) : null;
    })(t0);
  }

  /* *node* goes, and what is below closes up over its place. */
  function collapse(node, done) {
    node.inert = true;
    if (reduce() || !node.animate) { node.remove(); if (done) done(); return; }
    var cs = getComputedStyle(node);
    node.style.overflow = 'hidden';
    after(node.animate([
      { height: node.offsetHeight + 'px', minHeight: '0px', opacity: cs.opacity, paddingTop: cs.paddingTop, paddingBottom: cs.paddingBottom, marginTop: cs.marginTop, marginBottom: cs.marginBottom },
      { opacity: 0, offset: 0.4 },
      { height: '0px', minHeight: '0px', opacity: 0, paddingTop: '0px', paddingBottom: '0px', marginTop: '0px', marginBottom: '0px' }
    ], { duration: slow() + 150, easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' }), function () { node.remove(); if (done) done(); });
  }

  /* *node* comes, and what is below makes room for it as it grows. */
  function growIn(node) {
    if (reduce() || !node.animate) return;
    var h = node.offsetHeight;
    var cs = getComputedStyle(node);
    node.style.overflow = 'hidden';
    after(node.animate([
      { height: '0px', minHeight: '0px', opacity: 0, marginBottom: '0px', paddingTop: '0px', paddingBottom: '0px' },
      { height: h + 'px', minHeight: cs.minHeight, opacity: 1, marginBottom: cs.marginBottom, paddingTop: cs.paddingTop, paddingBottom: cs.paddingBottom }
    ], { duration: slow() + 80, easing: core.token('--ease-out', 'ease-out') }), function () { node.style.overflow = ''; });
  }

  /* One block takes another's place; the height between them is eased, so nothing below jumps. */
  function morph(old, neu) {
    var h0 = old.offsetHeight;
    old.replaceWith(neu);
    if (reduce() || !neu.animate) return;
    var h1 = neu.offsetHeight;
    neu.style.overflow = 'hidden';
    after(neu.animate([{ height: h0 + 'px' }, { height: h1 + 'px' }], { duration: slow() + 80, easing: core.token('--ease-out', 'ease-out') }),
      function () { neu.style.overflow = ''; });
    var inner = neu.querySelector(':scope > div');
    anim(inner, [{ opacity: 0, transform: 'translateY(3px)' }, { opacity: 1, transform: 'none' }], dur(), { delay: 60, fill: 'backwards' });
  }

  /* ── What the server knows ── */

  /* Keeps in flight hold a refresh back until the last one settles, so a row
     whose request has not finished is not put back by an earlier answer. keepGen
     moves whenever a keep starts or ends, and refreshSeq with each refresh: an
     answer asked for before either moved is out of date. */
  var keepsInFlight = 0;
  var keepGen = 0;
  var refreshSeq = 0;
  var refreshWaiting = false;
  var listsFrom = ''; // the figures the lists on show were asked for with
  var listsStale = false; // a list has not come, or newer ones were on their way
  var stillReading = false; // the server had nothing to tell yet, and said it is reading the disks

  /* A first reading of the disks takes long on some servers: not a failure, so what it will
     fill goes on loading. */
  function beingRead(err) { return !!(err && err.data && err.data.detail && err.data.detail.reading); }

  function get(url) {
    return MM.api.get(url).then(function (data) { return { data: data }; }, function (err) { return { error: true, silent: err.status === 503, reading: beingRead(err) }; });
  }

  /* What the figures say, apart from whether newer ones are coming: the lists are made from the
     same reading of the disks, so while this stands, so do they. */
  function figuresSay() {
    return JSON.stringify(stats, function (k, v) { return k === 'reading' || k === 'outdated' ? undefined : v; });
  }

  function listCame(data) { if (!data || data.reading) listsStale = true; }

  /* Ask again for everything that is, or will be, on show. Resolves true when the page shows the
     server's latest, false when a newer refresh does; rejects when it could not be had.
     *figures*: the figures, and the lists only if those say they may have changed. */
  function refresh(figures) {
    if (keepsInFlight > 0) { refreshWaiting = true; return Promise.resolve(false); }
    refreshWaiting = false;
    var seq = ++refreshSeq;
    var gen = keepGen;
    var lists = isOpen && !figures;
    clearTimeout(pollTimer); // or it would cut this one short
    if (lists) listsStale = true; // until they have come: a newer refresh may throw this one away
    return Promise.all([
      get('/api/dashboard/stats'),
      lists ? get('/api/dashboard/reclaimable?limit=' + (SHOW + 1)) : null,
      lists ? get('/api/dashboard/evicted') : null
    ]).then(whenLanded).then(function (got) {
      if (seq !== refreshSeq) return false;
      if (gen !== keepGen) return refresh();
      // Told that there are none, the figures from before are shown no longer.
      failed.stats = got[0].error && !(got[0].reading && !stats) && (!stats || got[0].silent || failed.stats);
      if (got[0].data) stats = got[0].data;
      stillReading = got.some(function (g) { return g && g.reading; });
      if (got[1]) {
        failed.recl = got[1].error && !got[1].reading && !recl;
        if (got[1].data) recl = got[1].data;
      }
      if (got[2]) {
        failed.evicted = got[2].error && !evicted;
        if (got[2].data) evicted = got[2].data;
      }
      if (lists) {
        listsFrom = figuresSay();
        listsStale = false;
        listCame(got[1].data);
        if (got[2].error) listsStale = true;
      }
      render();
      if (lists) loadHeavy();
      schedule();
      if (got.some(function (g) { return g && g.error; })) throw new Error('refresh failed');
      if (figures && isOpen && (figuresSay() !== listsFrom || (listsStale && !stats.reading))) return refresh();
      return true;
    });
  }

  function refreshQuietly(figures) { refresh(figures).catch(function () {}); }

  function behind() { return !stats || failed.stats || stats.reading; }

  /* A tab nobody sees asks nothing; seen again, it asks at once for what it has open or what the
     meter still lacks. */
  function seen() { return document.visibilityState !== 'hidden'; }

  document.addEventListener('visibilitychange', function () {
    if (seen() && (isOpen || behind())) refreshQuietly(!listsStale);
  });

  /* While open, the panel follows the server: often while room is made or a title comes back.
     Closed, it asks only until the meter has the newest figures. */
  function schedule() {
    clearTimeout(pollTimer);
    if (!behind()) asks = 0;
    if (!isOpen) {
      if (behind()) pollTimer = setTimeout(MM.api.poll(function () { if (seen()) refreshQuietly(); }), AGAIN_MS[Math.min(asks++, AGAIN_MS.length - 1)]);
      return;
    }
    var now = Date.now();
    var coming = Object.keys(again).filter(function (id) { return !again[id].done; });
    var busy = stats && stats.notices.some(function (n) { return n.kind === 'making_room'; }) ||
      coming.some(function (id) { return now - again[id].since < AGAIN_FAST_MS; });
    pollTimer = setTimeout(MM.api.poll(function () {
      if (!seen()) return;
      if (coming.length) followDownloads();
      refreshQuietly(true);
    }), busy || stillReading || (stats && stats.reading) ? LIVE_MS : IDLE_MS);
  }

  function heavyUrl(k) {
    return '/api/dashboard/heaviest?kind=' + k + '&limit=' + HEAVIEST +
      (undone[k] || []).map(function (id) { return '&also=' + encodeURIComponent(id); }).join('');
  }

  /* The heaviest titles of each kind that has any. The old list stands until the new one comes. */
  function loadHeavy(only) {
    if (!stats) return;
    var gen = only ? heavyGen : ++heavyGen;
    LISTED.forEach(function (k) {
      if (only && k !== only) return;
      var kind = stats.storage.kinds[k];
      if (!kind) { delete heavy[k]; return; }
      // A kind with no titles has nothing to ask for: its list is empty, never on its way.
      if (!kind.titles) { heavy[k] = { state: 'ok', items: [], titles: 0 }; return; }
      if (!heavy[k] || heavy[k].state !== 'ok') heavy[k] = { state: 'loading' };
      MM.api.get(heavyUrl(k)).then(whenLanded).then(function (data) {
        if (gen !== heavyGen) return;
        listCame(data);
        var before = JSON.stringify(heavy[k].items);
        heavy[k] = { state: 'ok', items: data.items, titles: data.titles };
        if (JSON.stringify(data.items) !== before) heavyCame(k);
      }, function (err) {
        if (gen !== heavyGen) return;
        listCame();
        if (beingRead(err)) { stillReading = true; schedule(); return; }
        if (heavy[k].state === 'ok') return;
        heavy[k] = { state: 'failed' };
        heavyCame(k);
      });
    });
    if (drill && LISTED.indexOf(drill) >= 0) loadParts(drill);
  }

  /* The open kind's heaviest titles that stay, and that are reclaimable, so cutting the list to
     either is at once. */
  function loadParts(k) {
    var gen = ++partGen;
    var mine = parts[k] = parts[k] || {};
    ['stays', 'room'].forEach(function (part) {
      if (!mine[part] || mine[part].state !== 'ok') mine[part] = { state: 'loading' };
      MM.api.get(heavyUrl(k) + '&part=' + part).then(whenLanded).then(function (data) {
        if (gen !== partGen) return;
        listCame(data);
        var before = JSON.stringify(mine[part].items);
        mine[part] = { state: 'ok', items: data.items, titles: data.titles };
        if (pinned === part && drill === k && JSON.stringify(data.items) !== before) heavyCame(k);
      }, function (err) {
        if (gen !== partGen) return;
        listCame();
        if (beingRead(err)) { stillReading = true; schedule(); return; }
        if (mine[part].state === 'ok') return;
        mine[part] = { state: 'failed' };
        if (pinned === part && drill === k) heavyCame(k);
      });
    });
  }

  /* The titles the open kind shows: all its heaviest, or those of the part it is cut to. */
  function listOf(k) {
    return cutting(k) ? (parts[k] || {})[pinned] : heavy[k];
  }

  function cutting(k) { return drill === k && LISTED.indexOf(k) >= 0 && (pinned === 'stays' || pinned === 'room'); }

  function render() {
    // Figures from before the person's own press are drawn dim, until those that show it come.
    document.documentElement.classList.toggle('has-old-figures', !failed.stats && !!stats && !!stats.outdated);
    renderMeters();
    if (!isOpen) return;
    renderFoot();
    renderStorage();
    renderReclaimable();
    renderEvicted();
  }

  /* ── The figures ── */

  function idle() { return !!stats.storage.would_be; }

  /* What is reclaimable and counts towards Available: none with eviction off. */
  function counted() { return idle() ? 0 : stats.storage.reclaimable_bytes; }

  /* The disks said to be left out of the total; with downloads off it is all of them,
     as the notice says. */
  function heldDisks() {
    return stats.storage.disks.filter(function (d) { return d.held_by && d.held_by !== 'downloads_off'; });
  }

  function diskOf(key) { return stats.storage.disks.filter(function (d) { return d.key === key; })[0] || null; }

  /* 'none', 'idle', 'stopped', 'limit' or 'room': what a kind's reclaimable is, as it stands. */
  function roomKey(k) {
    var kind = stats.storage.kinds[k];
    if (k === 'other' || !kind || !kind.reclaimable_bytes && !held(kind)) return 'none';
    if (idle()) return 'idle';
    var h = held(kind);
    return h === 'limit' ? 'limit' : h ? 'stopped' : 'room';
  }

  /* A kind that lies only on disks that cannot be read: the total leaves it out. */
  function unread(k) {
    var kind = stats.storage.kinds[k];
    var on = (kind && kind.disks || []).map(diskOf).filter(Boolean);
    return on.length > 0 && on.every(function (d) { return !d.readable; });
  }

  /* What is reclaimable is not known when the libraries have folders but no disk could be read. */
  function blind() {
    var s = stats.storage;
    return s.configured && !s.disks.some(function (d) { return d.readable; });
  }

  function held(kind) {
    var by = null;
    (kind.disks || []).forEach(function (key) { var d = diskOf(key); if (d && d.held_by) by = by || d.held_by; });
    return by;
  }

  /* ── The meter ── */

  // Nothing to read because no library folder is set, which is not a failed disk.
  function noPaths() { return !stats.storage.readable && !stats.storage.disks.length; }

  function meters() { return toArray(document.querySelectorAll('[data-space-open]')); }

  function meterLabel() {
    var s = stats.storage;
    return 'Storage: ' + size(s.available_bytes) + ' available of ' + size(s.total_bytes) + ': ' +
      size(s.free_bytes) + ' free and ' + size(counted()) + ' reclaimable' + (stats.outdated ? ', being read again' : '');
  }

  function renderMeters() {
    toArray(document.querySelectorAll('.space-meter')).forEach(function (b) {
      if (!stats && !failed.stats) return; // still loading
      b.removeAttribute('aria-busy');
      var s = !failed.stats && stats && stats.storage;
      if (!s || !s.readable || !s.total_bytes) {
        b.textContent = '';
        b.className = 'space-meter';
        var unset = !!s && stats.show_storage && noPaths();
        // Figures that did not come are asked for again; meanwhile the meter says so.
        var cant = !s ? 'Can’t load' : stats.show_storage && !unset ? 'Can’t read' : '';
        var words = cant || (unset ? 'Not set up' : 'Storage');
        if (cant || unset) b.classList.add('space-meter--off');
        var said = el('span', 'space-meter__say', words);
        if (cant) said.append(el('span', 'space-meter__word', ' storage'));
        // The words lie over the blank room the figures would fill, so nothing in the header moves.
        add(b, el('span', 'space-meter__bar space-meter__blank'), el('span', 'space-meter__free space-meter__room space-meter__blank'),
          add(el('span', 'space-meter__off'), MM.dom.icon('i-hard-drive'), said));
        b.setAttribute('aria-label', (!s ? 'Storage: couldn’t load' : cant ? 'Storage: the disks can’t be read' : unset ? 'Storage, not set up' : words));
        return;
      }
      b.className = 'space-meter' + (s.level ? ' space-meter--' + s.level : '');
      var bar = b.querySelector('.space-meter__bar');
      var count = b.querySelector('.space-meter__free > .space-count');
      if (!bar || !count) {
        b.textContent = '';
        bar = add(el('span', 'space-meter__bar'), el('span', 'space-meter__held'), el('span', 'space-meter__fill'));
        var words2 = el('span', 'space-meter__free space-meter__room');
        count = el('span', 'space-count');
        add(words2, count, el('span', 'space-meter__word', ' available'));
        add(b, bar, words2);
      }
      bar.firstChild.style.setProperty('--held', 1 - s.free_bytes / s.total_bytes);
      bar.lastChild.style.setProperty('--used', Math.max(0, 1 - (s.free_bytes + counted()) / s.total_bytes));
      countTo(count, s.available_bytes);
      b.setAttribute('aria-label', meterLabel());
    });
  }

  /* ── Opening and closing ── */

  function hashOf(name) { return name === 'storage' ? 'storage' : 'storage-' + name; }

  function openPanel(name, from, byKey) {
    opener = from;
    show(name, true, byKey);
    watch.address.push('storage', watch.address.url({}, hashOf(name)));
  }

  function closePanel() { watch.address.close('storage'); }

  var hideTimer = null;
  var letPageGo = null;
  var left = null; // what had the focus as the panel went under something, and the key it is drawn again by

  /* The page is out of reach under the panel; its menus and toasts are not, so the
     panel is no aria-modal, which would hide them from a screen reader. */
  function holdPage() {
    MM.inertPage.hold(root);
    letPageGo = MM.dom.holdPage();
    document.documentElement.classList.add('has-space');
  }

  function releasePage() {
    MM.inertPage.release(root);
    document.documentElement.classList.remove('has-space');
    if (letPageGo) letPageGo();
    letPageGo = null;
  }

  function expanded(on) {
    meters().forEach(function (b) {
      if (b.classList.contains('space-meter')) b.setAttribute('aria-expanded', on ? 'true' : 'false');
    });
  }

  /* *fresh*: as a first opening; not Back, which finds the panel as it was left.
     *byKey*: a key opened it, so the focus goes on to the tabs. */
  function show(name, fresh, byKey) {
    clearTimeout(hideTimer);
    land();
    closeMenus();
    isOpen = true;
    MM.dom.placed(root);
    root.hidden = false;
    root.inert = false;
    root.classList.remove('is-under');
    panel.style.transform = '';
    releasePage();
    holdPage();
    expanded(true);
    if (fresh) {
      drill = null;
      pinned = '';
      told = {};
      making = {};
      storageShape = '';
    }
    setTab(name, false);
    loadingPanes();
    render();
    void panel.offsetWidth; // start the entrance from the closed look
    root.classList.add('is-open');
    placeInk(false);
    // Safari rings whatever a script focuses after a press it gave no focus to.
    if (fresh) (byKey ? tabButton(tab) : panel).focus({ preventScroll: true });
    if (name === 'storage' && !drill) {
      toArray(panes.storage.querySelectorAll('.space-seg')).forEach(function (s, i) {
        anim(s, [{ opacity: 0, transform: 'scaleX(.6)' }, { opacity: 1, transform: 'none' }], dur() + i * 20);
      });
    }
    refreshQuietly();
  }

  /* A toast over the foot of the pane takes room there while it shows: the pane ends above it, so
     nothing is hidden behind it and nothing is scrolled but for a list at its end. The room is made at once, before the toast
     has begun to show; it is given back, easing, only once the toast has gone from that place. */
  var toastBox = null;
  var toastRoomNow = 0;
  var roomHeld = 0; // an Undo on its way keeps its toast's room for the toast that answers it

  function toastRoom() {
    var host = byId('ui-toast-host');
    var pane = panes[tab];
    var room = 0;
    var wrong = false; // the room is an error's
    var covered = false;
    if (isOpen && host) {
      var p = pane.parentNode.getBoundingClientRect();
      var f = foot.getBoundingClientRect();
      // Each toast, a leaving one too: it fades where it stood, out of the host's flow.
      toArray(host.children).forEach(function (t) {
        var h = t.getBoundingClientRect();
        if (!h.height || h.left >= p.right || h.right <= p.left) return;
        var need = h.top < p.bottom && h.bottom > p.top + p.height / 2 ? Math.ceil(p.bottom - h.top + 8) : 0;
        if (need > room) {
          room = need;
          wrong = t.classList.contains('ui-toast--error');
        }
        if (h.bottom > f.top && h.top < f.bottom) covered = true;
      });
    }
    foot.classList.toggle('is-covered', covered);
    if (roomHeld && isOpen) room = Math.max(room, toastRoomNow);
    if (room === toastRoomNow) return;
    var more = room > toastRoomNow;
    toastRoomNow = room;
    var box = pane.parentNode;
    // Read before the room is made: a list scrolled to its end stays there, its last row whole.
    // Not for an error, which can be tall: the list would jump by all its height.
    var atEnd = more && !wrong && pane.scrollTop > 0 && pane.scrollHeight - pane.clientHeight - pane.scrollTop <= 1;
    if (more) box.classList.add('is-room');
    box.style.setProperty('--space-toast', room + 'px');
    if (more) { void pane.offsetHeight; box.classList.remove('is-room'); }
    if (atEnd) pane.scrollTop = pane.scrollHeight - pane.clientHeight;
  }

  function watchToasts() {
    var host = byId('ui-toast-host');
    if (!host || host === toastBox || !window.ResizeObserver) return;
    toastBox = host;
    var seen = new ResizeObserver(toastRoom);
    seen.observe(host);
    new MutationObserver(toastRoom).observe(host, { childList: true });
  }

  if (window.MutationObserver) new MutationObserver(watchToasts).observe(document.body, { childList: true });
  watchToasts();

  /* What had the focus may have been drawn again since: the one now in its place has it. */
  function refocus() {
    var to = !left ? null : root.contains(left.node) ? left.node : left.key ? root.querySelector(left.key) : null;
    if (!to) return;
    to.focus({ preventScroll: true });
  }

  /* As it was left, with the focus where it was. */
  function comeBack(name) {
    show(name, false);
    refocus();
    setTimeout(function () {
      if (isOpen && !root.contains(document.activeElement)) panel.focus({ preventScroll: true });
    }, 0);
  }

  /* *under*: something opened over it, and has the focus; *from*: what was pressed for it, which
     WebKit gives no focus. */
  function hide(under, from) {
    if (!isOpen) return;
    isOpen = false;
    schedule();
    stay();
    var active = from || document.activeElement;
    left = root.contains(active) ? { node: active, key: focusKey(active) } : null;
    land();
    // What it asks is of the panel: it must not outlive it, over a page that has the focus.
    window.UIFeedback.dismissConfirm();
    closeMenus();
    root.classList.remove('is-open');
    root.classList.toggle('is-under', !!under);
    panel.style.transform = '';
    releasePage();
    root.inert = true;
    expanded(false);
    hideTimer = setTimeout(function () { root.hidden = true; }, reduce() ? 0 : slow());
    if (under) return;
    var to = opener && document.body.contains(opener) && opener.getClientRects().length ? opener
      : meters().filter(function (b) { return b.getClientRects().length; })[0];
    if (to) to.focus({ preventScroll: true });
  }

  var HEADINGS = { reclaimable: 'Reclaimable', evicted: 'Evicted' };

  watch.address.layer({
    name: 'storage',
    // Above Settings, which has a way to it.
    depth: 47,
    hash: true,
    heading: function (name) { return HEADINGS[name] || 'Storage'; },
    read: function (here) {
      var m = /^storage(?:-(reclaimable|evicted))?$/.exec(here.hash);
      return m && (!m[1] || panes[m[1]]) ? m[1] || 'storage' : null;
    },
    open: function (name, how) {
      if (isOpen) { setTab(name, true); return; }
      var from = how === 'pop' && gridNode() && !gridNode().hidden && gridNode().hasAttribute('inert') ? takeOff(gridSpots()) : null;
      // Back to the panel: address.js puts the focus where it was, if that is still there.
      if (how !== 'pop') opener = null;
      if (how === 'pop') comeBack(name);
      else show(name, true);
      if (from) fly(from, panelSpots, panel);
    },
    close: function (how) {
      // Forward to All titles: it has the focus, and its place once the page is back at its scroll.
      var ahead = how === 'pop' && gridNode() && (gridNode().hidden || gridNode().hasAttribute('inert')) && new URLSearchParams(watch.address.location().search).get('all') === 'library';
      var from = ahead ? takeOff(panelSpots()) : null;
      hide(ahead || how === 'push');
      if (ahead) Promise.resolve().then(function () {
        watch.grid.rest();
        if (!gridNode().hidden) arrive(from);
      });
    }
  });

  /* ── To All titles and back ── */

  function gridNode() { return byId('watch-all'); }

  var going = null; // the titles asked for, while it is on its way: its href, and off(), which calls it off
  var sorry = null; // the toast that says it could not be had
  var landing = null; // ends the flight in the air
  var flying = []; // what is in it
  var waiting = []; // what came meanwhile and would draw the panel again under it

  function seeAll(all, e) {
    if (!watch.library || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    goTo(all.href);
  }

  function goTo(href) {
    if (going && going.href === href) return;
    stay();
    if (sorry) window.UIFeedback.dismiss(sorry);
    sorry = null;
    var from = null;
    var mine = going = { href: href };
    markBusy();
    mine.off = watch.library.open(href, {
      leave: function () { goingOver(); from = takeOff(panelSpots()); },
      arrive: function () { arrive(from); },
      fail: function () {
        goingOver();
        sorry = window.UIFeedback.toast('Couldn’t load the titles.', { variant: 'error', action: {
          label: 'Try again',
          onClick: function () {
            if (!isOpen) { watch.library.show(href); return; }
            var all = panes.storage.querySelector('.space-layer:not([inert]) .space-all');
            if (all) all.focus({ preventScroll: true });
            goTo(href);
          }
        } });
      }
    });
  }

  function goingOver() {
    going = null;
    markBusy();
  }

  /* The person goes elsewhere: All titles is no longer wanted. */
  function stay() {
    if (!going) return;
    var off = going.off;
    goingOver();
    off();
  }

  function markBusy() {
    toArray(root.querySelectorAll('.space-all')).forEach(function (all) {
      if (going && going.href === all.href) all.setAttribute('aria-busy', 'true');
      else all.removeAttribute('aria-busy');
    });
  }

  /* Where each title stands: in the panel's list, and in All titles. A row the panel cuts off
     is left to it: it would fly over what cuts it. */
  function panelSpots() {
    if (tab !== 'storage') return [];
    var box = panes.storage.getBoundingClientRect();
    return toArray(panes.storage.querySelectorAll('.space-layer:not([inert]) a.space-heavy__row')).map(function (a) {
      return { ref: a.getAttribute('data-title-ref'), pic: a.querySelector('.space-mini'), name: a.querySelector('b') };
    }).filter(function (s) {
      var pic = s.pic.getBoundingClientRect();
      return pic.top >= box.top && pic.bottom <= box.bottom;
    });
  }

  function gridCards() { return gridNode() ? toArray(gridNode().querySelectorAll('.watch-card:not(.is-gone)')) : []; }

  function gridSpots() {
    return gridCards().map(function (card) {
      var link = card.querySelector('[data-title-ref]');
      return link && { ref: link.getAttribute('data-title-ref'), pic: card.querySelector('.watch-card__poster'), name: card.querySelector('.watch-card__title'), row: card };
    }).filter(Boolean);
  }

  function measure(s) {
    var look = getComputedStyle(s.name);
    return { picAt: s.pic.getBoundingClientRect(), nameAt: s.name.getBoundingClientRect(), size: parseFloat(look.fontSize) * new DOMMatrix(look.transform).a };
  }

  /* The titles in sight, measured before they give way; those in the air, where they are. */
  function takeOff(spots) {
    var air = {};
    flying.forEach(function (s) { air[s.ref] = Object.assign(measure(s), { aloft: true }); });
    land();
    var area = core.clearArea();
    return spots.map(function (s) { return Object.assign(s, air[s.ref] || measure(s)); }).filter(function (s) {
      return s.aloft || (s.picAt.bottom > area.top && s.picAt.top < area.bottom);
    });
  }

  function land() { if (landing) landing(); }

  /* What the server answers, held while titles are in the air: drawn then, the panel would show
     them a second time. */
  function whenLanded(got) {
    return !landing ? got : new Promise(function (resolve) { waiting.push(function () { resolve(got); }); });
  }

  function arrive(from) {
    var flown = fly(from, gridSpots, gridNode());
    if (reduce()) return;
    gridCards().forEach(function (card) {
      if (flown.indexOf(card) >= 0 || !card.animate || card.getBoundingClientRect().top > window.innerHeight) return;
      card.animate([{ opacity: 0, transform: 'translateY(8px)' }, { opacity: 1, transform: 'none' }],
        { duration: dur(), delay: fast(), easing: core.token('--ease-out', 'ease-out'), fill: 'backwards' });
    });
  }

  /* Carry the poster and the name of each title from where it was to where *spots()* has it now,
     in *box*, which is itself still moving in. Returns the rows that were carried. */
  function fly(from, spots, box) {
    if (!box.animate) return [];
    if (reduce()) {
      box.animate([{ opacity: 0 }, { opacity: 1 }], { duration: fast() });
      return [];
    }
    var m = new DOMMatrix(getComputedStyle(box).transform);
    var air = el('div', 'space-flight');
    air.setAttribute('aria-hidden', 'true');
    var area = core.clearArea();
    air.style.clipPath = 'inset(' + area.top + 'px 0 ' + (window.innerHeight - area.bottom) + 'px)';
    var pairs = [];
    spots().forEach(function (to) {
      var was = from.filter(function (f) { return f.ref === to.ref; })[0];
      if (was) pairs.push([was, to]);
    });
    if (!pairs.length) return [];
    var shades = [];
    var aloft = [];

    function carry(node, was, now, scale, delay) {
      node.classList.add('space-flight__it');
      Object.assign(node.style, { left: now.left - m.m41 + 'px', top: now.top - m.m42 + 'px', width: Math.ceil(now.width) + 'px' });
      air.append(node);
      node.animate([
        { transform: 'translate(' + (was.left - now.left + m.m41) + 'px, ' + (was.top - now.top + m.m42) + 'px) scale(' + scale + ')' },
        { transform: 'none' }
      ], { duration: slow(), delay: delay, easing: core.token('--ease-out', 'ease-out'), fill: 'backwards' });
    }

    pairs.forEach(function (pair, i) {
      var was = pair[0];
      var to = pair[1];
      var look = getComputedStyle(to.pic);
      var picNow = to.pic.getBoundingClientRect();
      var nameNow = to.name.getBoundingClientRect();
      var img = was.pic.querySelector('img');
      var pic = el('span', 'space-flight__pic');
      if (img && img.naturalWidth) {
        var copy = el('img');
        copy.alt = '';
        copy.src = img.src;
        pic.append(copy);
      }
      // A lazy picture would come only after its place was shown.
      var there = to.pic.querySelector('img');
      if (there) there.loading = 'eager';
      pic.style.height = picNow.height + 'px';
      pic.style.borderRadius = look.borderRadius;
      var delay = was.aloft ? 0 : i * 12;
      carry(pic, was.picAt, picNow, was.picAt.width / picNow.width, delay);

      look = getComputedStyle(to.name);
      var name = el('span', 'space-flight__name', to.name.textContent);
      ['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'letterSpacing', 'color'].forEach(function (k) { name.style[k] = look[k]; });
      // A name of one line in a box that cuts it, as the panel's is.
      if (look.whiteSpace === 'nowrap') name.classList.add('space-flight__name--cut');
      carry(name, was.nameAt, nameNow, was.size / parseFloat(look.fontSize), delay);
      aloft.push({ ref: to.ref, pic: pic, name: name });
      shades.push(was.pic, was.name, to.pic, to.name);
    });

    shades.forEach(function (n) { n.style.opacity = '0'; });
    document.body.append(air);
    var ENDS = ['wheel', 'touchmove', 'keydown', 'resize'];
    var SCROLLS = /^(Arrow(Up|Down)|Page(Up|Down)|Home|End| )$/;
    var timer = setTimeout(end, slow() + pairs.length * 12);
    function end(e) {
      // Back on the keyboard is pressed with one of these: the titles turn round where they are.
      // What scrolls with one, such as Cmd and Down, moves the page under them.
      if (e && (e.altKey || e.metaKey || e.ctrlKey) && e.type === 'keydown' && !SCROLLS.test(e.key)) return;
      landing = null;
      flying = [];
      clearTimeout(timer);
      ENDS.forEach(function (type) { window.removeEventListener(type, end); });
      air.remove();
      shades.forEach(function (n) { n.style.opacity = ''; });
      // Not before what ended it has had its turn: it can have taken off again.
      setTimeout(function () { if (!landing) waiting.splice(0).forEach(function (go) { go(); }); }, 0);
    }
    ENDS.forEach(function (type) { window.addEventListener(type, end, { passive: true }); });
    landing = end;
    flying = aloft;
    return pairs.map(function (pair) { return pair[1].row; });
  }

  document.addEventListener('click', function (e) {
    if (!e.target.closest) return;
    var from = e.target.closest('[data-space-open]');
    var all = e.target.closest('.space-all');
    if (all) seeAll(all, e);
    // The meter opens the panel on the tab it was last left on; a link to a tab opens that one.
    else if (from) openPanel(from.classList.contains('space-meter') ? tab : from.getAttribute('data-space-open'), from, !e.detail);
    else if (isOpen && e.target.closest('[data-space-close]')) closePanel();
  });

  // Cleanup settings, or a notice's way to them: the panel gives way to Settings, which opens
  // from the link as it does anywhere.
  root.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href^="/settings"], a[href^="/?you="]');
    if (a && isOpen) hide(true, a);
  }, true);

  // A line's way to another tab, or to Downloads, which stands over the panel: once that has gone
  // the panel is there again, unless it led on to somewhere else.
  root.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('[data-space-go], [data-dl-open]');
    if (!a || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (a.hasAttribute('data-space-go')) { chooseTab(a.getAttribute('data-space-go'), true); return; }
    e.stopPropagation();
    hide(true, a);
    MM.downloads.panel.returnTo(function (onward) {
      if (isOpen || watch.address.top() !== 'storage') return;
      if (onward) { watch.address.close('storage'); return; }
      comeBack(tab);
    });
    document.querySelector('.dl-chip').click();
  });

  document.addEventListener('keydown', function (e) {
    if (!isOpen || e.key !== 'Escape' || e.defaultPrevented) return;
    if (watch.address.top() !== 'storage' || document.querySelector('.ui-confirm-overlay:not(.is-leaving)')) return;
    e.preventDefault();
    if (tab === 'storage' && drill) openKind(null);
    else closePanel();
  });

  /* Phones: pull the sheet down by its handle. */
  (function () {
    var grab = root.querySelector('.space__grab');
    var from = null;
    var by = 0;
    var since = 0;
    grab.addEventListener('pointerdown', function (e) {
      from = e.clientY;
      since = e.timeStamp;
      by = 0;
      grab.setPointerCapture(e.pointerId);
      panel.classList.add('is-dragged');
    });
    grab.addEventListener('pointermove', function (e) {
      if (from === null) return;
      by = Math.max(0, e.clientY - from);
      panel.style.transform = 'translateY(' + by + 'px)';
    });
    function drop(e) {
      if (from === null) return;
      from = null;
      panel.classList.remove('is-dragged');
      void panel.offsetWidth;
      panel.style.transform = '';
      if (e.type === 'pointerup' && (by > 120 || (by > 30 && by / (e.timeStamp - since) > 0.6))) closePanel();
    }
    grab.addEventListener('pointerup', drop);
    grab.addEventListener('pointercancel', drop);
  })();

  /* ── Tabs ── */

  function tabButton(name) { return byId('space-tab-' + name); }

  function placeInk(move) {
    var t = tabButton(tab);
    if (!t.offsetWidth) return;
    var was = getComputedStyle(ink).transform;
    var to = 'translate(' + t.offsetLeft + 'px, ' + (t.offsetTop || 0) + 'px) scaleX(' + t.offsetWidth / INK_W + ')';
    ink.style.transform = to;
    if (move) anim(ink, [{ transform: was }, { transform: to }], dur());
  }

  var swapTimer = null;

  function setTab(name, focus) {
    // A panel on its way out keeps the pane it is showing.
    if (!isOpen) return;
    var ahead = TABS.indexOf(name) > TABS.indexOf(tab) ? 1 : -1;
    var moved = name !== tab;
    if (moved) stay();
    TABS.forEach(function (k) {
      var on = k === name;
      tabButton(k).setAttribute('aria-selected', on ? 'true' : 'false');
      tabButton(k).tabIndex = on ? 0 : -1;
      panes[k].style.setProperty('--dir', on ? ahead : -ahead);
    });
    void panes[name].offsetWidth; // the pane comes from its own side
    // The old pane is gone before the new comes: the two never print over each other.
    var box = panes[name].parentNode;
    clearTimeout(swapTimer);
    box.classList.toggle('is-swap', moved && !reduce());
    swapTimer = setTimeout(function () { box.classList.remove('is-swap'); }, dur() * 2);
    TABS.forEach(function (k) {
      panes[k].classList.toggle('is-on', k === name);
      panes[k].inert = k !== name;
    });
    tab = name;
    if (name === 'evicted') setCount(0);
    closeMenus();
    placeInk(moved);
    if (focus) tabButton(name).focus({ preventScroll: true });
  }

  function chooseTab(name, focus) {
    setTab(name, focus);
    watch.address.replace('storage', watch.address.url({}, hashOf(name)));
  }

  root.querySelector('.space__tabs').addEventListener('click', function (e) {
    var t = e.target.closest('[data-space-tab]');
    if (t) chooseTab(t.getAttribute('data-space-tab'), false);
  });

  root.querySelector('.space__tabs').addEventListener('keydown', function (e) {
    var i = TABS.indexOf(tab);
    var to = e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowLeft' ? i - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? TABS.length - 1 : null;
    if (to === null) return;
    e.preventDefault();
    chooseTab(TABS[(to + TABS.length) % TABS.length], true);
  });

  window.addEventListener('resize', function () { if (isOpen) placeInk(false); });

  /* The Evicted tab's count of evictions come since it was last looked at. */
  function setCount(n) {
    var c = tabButton('evicted') && tabButton('evicted').querySelector('.space-tab__count');
    if (!c) return;
    var more = n > newCount;
    newCount = n;
    c.textContent = n ? String(n) : '';
    tabButton('evicted').setAttribute('aria-label', 'Evicted' + (n ? ', ' + plural(n, 'new title') : ''));
    if (!more || reduce()) return;
    c.classList.remove('is-pop');
    void c.offsetWidth;
    c.classList.add('is-pop');
  }

  /* ── The foot ── */

  var RULES = {
    downloads_off: 'Downloads are off, so nothing is evicted',
    idle: 'Evicts only when a disk needs room',
    off: 'Automatic eviction is off',
    waiting: 'A download is waiting for space'
  };

  function renderFoot() {
    if (!stats) return;
    var f = stats.foot || { state: 'idle' };
    var words = f.state === 'stopped' ? 'Eviction stopped on ' + (f.name || f.disk)
      : f.state === 'limit' ? 'Held by today’s limit on ' + (f.name || f.disk)
      : RULES[f.state] || RULES.idle;
    rule.setAttribute('data-rule', f.state === 'downloads_off' ? 'off'
      : RULES[f.state] || f.state === 'stopped' || f.state === 'limit' ? f.state : 'idle');
    say(rule.querySelector('.space__rule-say'), words);
  }

  /* ── States every tab has ── */

  function skel(cls) { return el('span', 'skel ' + cls); }

  /* Placeholders, in the panes that have nothing yet. */
  function loadingPanes() {
    TABS.forEach(function (k) {
      if (panes[k].firstChild) return;
      var box = el('div', 'space-skel');
      box.setAttribute('aria-busy', 'true');
      add(box, skel('space-skel__fig'), skel('space-skel__line'), skel('space-skel__bar'));
      for (var i = 0; i < 4; i++) box.append(skel('space-skel__row'));
      box.append(el('span', 'sr-only', 'Loading'));
      panes[k].append(box);
    });
  }

  function failure(words, retry) {
    var s = el('div', 'space-say');
    s.setAttribute('role', 'alert');
    var again2 = button('btn btn--secondary', 'Try again', retry);
    again2.prepend(MM.dom.icon('i-rotate-right'));
    return add(s, el('b', '', words), el('span', '', 'Nothing has changed. Check the connection and try again.'), again2);
  }

  function tryAgain(e) {
    var b = e.currentTarget;
    b.setAttribute('aria-disabled', 'true');
    function done() { b.removeAttribute('aria-disabled'); }
    refresh().then(done, done);
  }

  function empty(name, title, words, link) {
    var box = el('div', 'space-empty');
    box.tabIndex = -1;
    add(box, MM.dom.icon(name), el('b', '', title), el('p', '', words));
    if (link) {
      var a = el('a', 'btn btn--secondary', link[0]);
      a.href = link[1];
      box.append(a);
    }
    return box;
  }

  /* Redraw a pane, its place and the focus in it kept: a control that went hands the focus to
     *spare()*. */
  function redraw(pane, draw, spare) {
    var top = pane.scrollTop;
    var active = document.activeElement;
    var key = pane.contains(active) ? focusKey(active) : null;
    pane.textContent = '';
    draw();
    pane.scrollTop = top;
    if (key === null) return;
    var same = key && pane.querySelector(key);
    var to = same || (spare && spare()) || tabButton(tab);
    if (to) to.focus({ preventScroll: true });
  }

  function focusKey(node) {
    var k = node.getAttribute('data-k');
    if (k) return '.' + node.classList[0] + '[data-k="' + k + '"]';
    var id = node.getAttribute('data-space-keep');
    if (id) return '[data-space-keep="' + id + '"]';
    var note = node.closest('.space-notice');
    if (note) return '.space-notice[data-key="' + note.getAttribute('data-key') + '"]' + (note === node ? '' : ' ' + node.tagName.toLowerCase());
    if (node.classList.contains('space-all')) return '.space-layer:not([inert]) .space-all';
    return node.classList.contains('space-back') ? '.space-layer:not([inert]) .space-back' : '';
  }

  /* ── Notices ── */

  function disk(n) { return diskOf(n.disk) || { free_bytes: 0, keep_free_bytes: 0, reclaimable_bytes: 0 }; }

  /* What stays on the disk *key* and why: "34 films there are kept and 1 arrived today." */
  function keptOn(key) {
    var kept = 0;
    var arrived = 0;
    var units = {};
    LISTED.forEach(function (k) {
      var kind = stats.storage.kinds[k];
      if (!kind || (kind.disks || []).indexOf(key) < 0) return;
      kept += kind.kept || 0;
      arrived += kind.arrived_today || 0;
      units[KINDS[k].unit] = true;
    });
    var unit = Object.keys(units).length === 1 ? Object.keys(units)[0] : 'title';
    if (!kept && !arrived) return '';
    return (kept ? plural(kept, unit) + ' there ' + (kept === 1 ? 'is' : 'are') + ' kept' : '') +
      (kept && arrived ? ' and ' : '') + (arrived ? (kept ? arrived : plural(arrived, unit)) + ' arrived today' : '') + '.';
  }

  /* What making room has done and still lacks, as the server says it now. */
  function progressWords(n) {
    return n.evicted ? 'Evicted ' + plural(n.evicted, 'title') + '\u00a0·\u00a0' + size(n.freed_bytes) + ' freed\u00a0·\u00a0' + size(n.need_bytes) + ' still short'
      : size(n.need_bytes) + ' short\u00a0·\u00a0nothing evicted yet';
  }

  function progressShare(n) { return n.freed_bytes / (n.freed_bytes + n.need_bytes || 1); }

  /* What making room did, once its notice is gone: null when the disk says something else of it
     now, or nothing is known to have gone. */
  function roomMade(m) {
    if (stats.notices.some(function (n) { return n.disk === m.disk; })) return null;
    // The last eviction can fall between two asks: the list of what went has it.
    var went = [];
    (evicted ? evicted.groups : []).forEach(function (g) {
      if (m.title ? g.for_title !== m.title : g.for_title || g.keep_free_disk !== (m.name || m.disk)) return;
      went = went.concat(g.items.filter(function (it) { return Date.parse(it.at) >= Date.parse(m.since); }));
    });
    var count = Math.max(m.evicted, went.length);
    if (!count) return null;
    var bytes = Math.max(m.freed_bytes, went.reduce(function (n, it) { return n + it.size_bytes; }, 0));
    return { look: 'ok', icon: 'i-circle-check', head: 'Evicted ' + plural(count, 'title') + ', ' + size(bytes) + ', ' +
      (m.title ? 'for ' + nbTitle(m.title) : 'on ' + (m.name || m.disk)) + '.',
      more: 'Nothing else was touched.', where: ['storage', 'reclaimable'] };
  }

  var SETTINGS = '/settings#setg-cleanup';

  /* The libraries with no folder, by what they hold: "Your film library", "2 libraries". */
  function noFolderWords(libs) {
    var one = { movie: 'film', tv: 'TV', anime: 'anime' }, many = { movie: 'films', tv: 'TV', anime: 'anime' };
    if (libs.length === 1) {
      return libs[0].kind ? 'Your ' + one[libs[0].kind] + ' library has no folder set.' : 'A library has no folder set.';
    }
    var named = [], unknown = 0;
    libs.forEach(function (l) {
      if (!many[l.kind]) unknown++;
      else if (named.indexOf(many[l.kind]) < 0) named.push(many[l.kind]);
    });
    if (named.length && unknown) named.push(unknown === 1 ? 'one more' : unknown + ' more');
    var list = named.length > 1 ? named.slice(0, -1).join(', ') + ' and ' + named[named.length - 1] : named[0];
    return plural(libs.length, 'library', 'libraries') + ' have no folder set' + (list ? ': ' + list : '') + '.';
  }

  /* The downloads a stopped disk leaves waiting, as "A is waiting." or "A, B and 2 more are waiting." */
  function waitingWords(titles) {
    if (!titles.length) return '';
    var names = titles.slice(0, 2).map(nbTitle);
    var rest = titles.length - names.length;
    var who = rest > 0 ? names.join(', ') + ' and ' + rest + ' more'
      : names.length === 2 ? names[0] + ' and ' + names[1] : names[0];
    return who + (titles.length === 1 ? ' is' : ' are') + ' waiting.';
  }

  /* A notice as words: { look, icon, head, rest, more, act, turning }. */
  /* Old files an unfinished or failed swap still holds apart: put back by hand only where that
     was tried and failed. */
  function heldNotice(kind, files) {
    var one = files.length === 1;
    var whose = one ? nbTitle(files[0].title) : files.length + ' titles';
    var paths = files.map(function (f) { return (one ? '' : f.title + ': ') + f.path; }).join('; ') + '.';
    var newer = kind === 'held_newer';
    return { look: 'warn', icon: 'i-triangle-exclamation',
      head: newer ? 'mediaman kept the old cop' + (one ? 'y' : 'ies') + ' of ' + whose + ' apart.' : 'mediaman holds the only copy of ' + whose + '.',
      rest: newer
        ? ' A newer copy is in the library, so ' + (one ? 'it wasn’t' : 'they weren’t') + ' put back. Delete ' + (one ? 'it' : 'them') + ' if you don’t need ' + (one ? 'it' : 'them') + ': ' + paths
          : ' It couldn’t put ' + (one ? 'it' : 'them') + ' back in the library. Move ' + (one ? 'it' : 'each') + ' back by hand from ' + paths };
  }

  function noticeOf(n, where) {
    var title = n.title ? nbTitle(n.title) : '';
    var d = n.name || n.disk;
    switch (n.kind) {
      case 'making_room':
        var keep = disk(n).keep_free_bytes;
        return { look: 'info', icon: 'i-rotate-right', turning: true, head: title ? 'Making room for ' + title + '.' : 'Making room on ' + d + '.',
          rest: title
            ? ' The longest untouched titles on ' + d + ' are evicted until it fits' + (keep ? ', with ' + nb(size(keep)) + ' still kept free' : '') + '.'
            : ' ' + d + ' has less free than the ' + nb(size(keep)) + ' it keeps, so the longest untouched titles are evicted.',
          progress: n };
      case 'waits':
        return { look: 'info', icon: 'i-clock', head: n.say };
      case 'waiting':
        var need = nb(size(n.need_bytes));
        if (where === 'reclaimable') {
          return { look: 'warn', icon: 'i-triangle-exclamation', head: title ? title + ' is waiting for ' + need + ' on ' + d + '.' : d + ' is waiting for ' + need + ' more free space.',
            rest: ' Undo a keep, or delete something by hand, and it carries on by itself.' };
        }
        var w = disk(n);
        var free = nb(size(w.free_bytes)) + ' is free there';
        var keeps = w.keep_free_bytes ? nb(size(w.keep_free_bytes)) : '';
        // A disk held for today counts nothing as reclaimable, whatever is on it.
        var tail = w.held_by === 'limit' ? 'nothing there can be evicted for it now.'
          : !w.reclaimable_bytes ? 'nothing there is reclaimable.'
          : w.reclaimable_bytes < n.need_bytes ? 'evicting what can go there would not be enough.' : 'nothing there could be evicted for it now.';
        return { look: 'warn', icon: 'i-triangle-exclamation', head: title ? title + ' is waiting for space.' : d + ' is short of space.',
          rest: title
            ? ' It needs ' + need + ' more on ' + d + '. ' + free + (keeps ? ', the disk keeps ' + keeps + ' free' : '') + ', and ' + tail
            : ' It needs ' + need + ' more free to keep ' + keeps + ' free. ' + free + ', and ' + tail,
          more: keptOn(n.disk), link: ['See what is kept', '/?all=library&type=kept'] };
      case 'limit':
        var day = nb(n.allow_gb + ' GB');
        var needs = title ? ' ' + title + ' needs ' + nb(size(n.need_bytes)) + ' there' : '';
        return { look: 'warn', icon: 'i-triangle-exclamation', head: 'Eviction on ' + d + ' is held by today’s limit.',
          rest: n.next_bytes ? (needs ? needs + '.' : '') +
            ' The next title to go is ' + nb(size(n.next_bytes)) + ', more than the ' + day +
            ' a day mediaman may evict from one disk, so it stays.'
            : !needs ? ' mediaman has evicted all it may from one disk today.'
            : !n.goes_on ? needs + ', more than the ' + day + ' a day mediaman may evict from one disk, so nothing was evicted.'
            : !n.left_bytes ? needs + ', and nothing is left of today’s limit.'
            : n.need_bytes > n.left_bytes ? needs + ', more than the ' + nb(size(n.left_bytes)) + ' left of today’s limit.'
            : needs + '. Only ' + nb(size(n.left_bytes)) + ' of today’s limit is left, less than the next title to go there.',
          more: n.goes_on ? 'It goes on by itself tomorrow, or allow more now:' : 'It waits until you allow more:',
          act: ['allow', 'Allow ' + n.allow_gb + ' GB more today'] };
      case 'untrusted':
        return { look: 'warn', icon: 'i-triangle-exclamation', head: 'Eviction has stopped on ' + d + '.',
          rest: ' mediaman can’t trust the disk' + (n.reason ? ': ' + n.reason : '') + '.',
          more: 'It looks again by itself, and carries on once the disk is right.' };
      case 'stopped':
        return { look: 'warn', icon: 'i-triangle-exclamation', head: 'Eviction has stopped on ' + d + '.',
          rest: n.reason === 'no_rise' || !n.reason
            ? ' Its free space did not rise after ' + (title || 'a title') + ' was evicted, so mediaman stopped there; something else may have used it.'
            : ' Something went wrong evicting ' + (title || 'a title') + ', so mediaman stopped there.',
          more: 'A recycle bin or a snapshot may be holding the files.', also: waitingWords(n.waiting || []),
          act: ['check', 'Check the disk again'] };
      case 'no_folder':
        var lone = (n.libraries || []).length === 1;
        return { look: 'warn', icon: 'i-triangle-exclamation', head: noFolderWords(n.libraries || []),
          rest: ' mediaman can’t tell which disk ' + (lone ? 'it is' : 'they are') + ' on, so nothing in ' + (lone ? 'it' : 'them') + ' is ever evicted to make room.',
          link: ['Set a folder in Settings', '/settings#setg-libraries'] };
      case 'plex_server':
        return { look: 'warn', icon: 'i-triangle-exclamation', head: 'mediaman is deleting nothing.', rest: ' ' + n.reason,
          link: ['Open Overview', '/settings/overview'] };
      case 'cannot_tell':
        return { look: 'warn', icon: 'i-triangle-exclamation', head: 'mediaman can’t tell if ' + (title || 'a download') + ' fits.',
          rest: n.detail ? ' ' + n.detail : '' };
      case 'held_file':
      case 'held_newer':
        return heldNotice(n.kind, n.files || []);
      case 'downloads_off':
        return { look: 'warn', icon: 'i-triangle-exclamation', head: 'Downloads are switched off on this server.',
          rest: ' Nothing is evicted to make room and nothing new is downloaded until they are switched on again.' };
      case 'off':
        if (where === 'reclaimable') {
          return { look: 'info', icon: 'i-circle-info', head: 'Automatic eviction is off.',
            rest: ' Nothing here is evicted. This is the order it would happen in if it were on.' };
        }
        return { look: 'info', icon: 'i-circle-info', head: 'Automatic eviction is off.',
          rest: ' Nothing is evicted to make room, so a download that does not fit waits.',
          link: ['Open Cleanup settings', SETTINGS] };
      case 'upgrade':
        return { look: 'info', icon: 'i-circle-info', head: 'Cleanup works differently now.',
          rest: ' Titles are no longer deleted on a date. They stay until a disk needs the room, and then the longest untouched are evicted first.',
          more: (n.called_off ? plural(n.called_off, 'scheduled deletion') + (n.called_off === 1 ? ' was' : ' were') + ' called off. ' : '') + 'Kept titles are still kept.',
          act: ['seen', 'Got it'] };
    }
    return null;
  }

  function noticeNode(key, w) {
    var box = el('div', 'space-notice' + (w.look === 'info' ? ' space-notice--info' : w.look === 'ok' ? ' space-notice--ok' : ''));
    box.setAttribute('role', w.look === 'warn' ? 'alert' : 'status');
    box.setAttribute('data-key', key);
    box.tabIndex = -1; // holds the focus of a button it no longer has
    var body = el('div');
    var first = el('p');
    add(first, el('b', '', w.head), w.rest ? text(w.rest) : null);
    body.append(first);
    if (w.more) body.append(el('p', '', w.more));
    if (w.also) body.append(el('p', '', w.also));
    if (w.progress) {
      var sayLine = el('p', 'space-notice__say', progressWords(w.progress));
      sayLine.__said = sayLine.textContent;
      sayLine.setAttribute('aria-live', 'off'); // figures alone, moving every few seconds
      var bar = el('div', 'space-prog');
      bar.setAttribute('role', 'progressbar');
      bar.setAttribute('aria-label', 'Room made so far');
      var fill = el('i');
      fill.style.setProperty('--p', progressShare(w.progress));
      bar.append(fill);
      add(body, sayLine, bar);
    }
    if (w.act) {
      var b = button('btn btn--sm btn--secondary', w.act[1]);
      b.setAttribute('data-act', w.act[0]);
      body.append(b);
    }
    if (w.link) {
      var a = el('a', 'btn btn--sm btn--secondary', w.link[0]);
      a.href = w.link[1];
      body.append(a);
    }
    return add(box, MM.dom.icon(w.icon, w.turning ? 'is-turning' : ''), body);
  }

  function sigOf(w) { return [w.look, w.head, w.rest, w.more, w.also, w.act && w.act[1], w.link && w.link[0]].join('|'); }

  /* The notices a tab shows, the panel's own in the place of the server's they answer. */
  function noticesFor(where) {
    var out = [];
    var keys = {};
    stats.notices.forEach(function (n) {
      if ((n.tabs || ['storage']).indexOf(where) < 0) return;
      var key = n.kind + ':' + (n.disk || '');
      if (stats.outdated && told[key]) return; // the notice from before the press it answers
      keys[key] = true;
      if (n.kind === 'making_room') making[key] = n;
      if (told[key] === 'gone') return;
      delete told[key]; // what the panel said of the last one is over
      var w = noticeOf(n, where);
      if (w) out.push({ key: key, w: w, n: n });
    });
    // Making room that ended: what it did stays in its place.
    Object.keys(making).forEach(function (key) {
      if (keys[key]) return;
      var done = roomMade(making[key]);
      delete making[key];
      if (done) told[key] = done;
    });
    Object.keys(told).forEach(function (key) {
      var t = told[key];
      if (keys[key] || t === 'gone' || (t.where || ['storage']).indexOf(where) < 0) return;
      out.push({ key: key, w: t });
    });
    return out;
  }

  /* The notice's words with its figures left out, and whole the names *n* gives it to speak of:
     a title can differ from another only in its digits. With no *n* its words never move. */
  function gist(w, n) {
    if (!n) return sigOf(w);
    var names = [n.title, n.name, n.waiting, (n.files || []).map(function (f) { return [f.title, f.path]; })];
    return sigOf(w).replace(/<?\d+(\.\d+)?(\s[KMGTP]B)?/g, '#') + JSON.stringify(names);
  }

  /* Only figures moved: they are written where they stand, so the control with the focus stays,
     and an alert is not read out again. */
  function patchNotice(node, neu) {
    var body = node.lastChild;
    body.setAttribute('aria-live', 'off');
    toArray(neu.lastChild.children).forEach(function (part, i) {
      var old = body.children[i];
      if (old.classList.contains('space-notice__say') || old.classList.contains('space-prog') || old.textContent === part.textContent) return;
      old.textContent = '';
      toArray(part.childNodes).forEach(function (c) { old.append(c); });
    });
  }

  /* The notice takes another's place, the focus on the same control where the new one has it. */
  function swapNotice(node, neu) {
    var active = document.activeElement;
    var held = node.contains(active);
    var control = held && active !== node ? active.tagName.toLowerCase() : null;
    morph(node, neu);
    if (held) (control && neu.querySelector(control) || neu).focus({ preventScroll: true });
  }

  /* Bring a tab's notices into line: a new one grows in, one that says something else takes the
     old one's place, one that went closes up; figures move in place. */
  function syncNotices(box, where) {
    var want = noticesFor(where);
    var have = {};
    toArray(box.children).forEach(function (n) { if (!n.inert) have[n.getAttribute('data-key')] = n; });
    var wanted = {};
    var prev = null;
    want.forEach(function (x) {
      wanted[x.key] = true;
      var node = have[x.key];
      var sig = sigOf(x.w);
      if (!node) {
        node = noticeNode(x.key, x.w);
        box.insertBefore(node, prev ? prev.nextSibling : box.firstChild);
        if (box.__drawn) growIn(node);
      } else if (node.__sig !== sig) {
        var neu = noticeNode(x.key, x.w);
        if (node.__gist === gist(x.w, x.n) && node.lastChild.children.length === neu.lastChild.children.length) {
          patchNotice(node, neu);
        } else {
          swapNotice(node, neu);
          node = neu;
          // A status that takes another's place goes unread; an alert that comes is read.
          if (x.w.look !== 'warn') live.textContent = x.w.head + (x.w.rest || '');
        }
      }
      node.__sig = sig;
      node.__gist = gist(x.w, x.n);
      if (x.w.progress) {
        say(node.querySelector('.space-notice__say'), progressWords(x.w.progress));
        node.querySelector('.space-prog > i').style.setProperty('--p', progressShare(x.w.progress));
      }
      prev = node;
    });
    Object.keys(have).forEach(function (key) { if (!wanted[key]) closeNotice(have[key]); });
    box.__drawn = true;
  }

  /* A notice closes up, and the focus it held goes to its tab. */
  function closeNotice(node) {
    if (node.contains(document.activeElement)) tabButton(tab).focus({ preventScroll: true });
    collapse(node);
  }

  function notices(where) {
    var box = el('div', 'space-notices');
    box.setAttribute('data-where', where);
    return box;
  }

  /* A notice's button: what it asks is done, and the notice says so in its place. */
  function act(b) {
    if (b.getAttribute('aria-disabled') === 'true') return;
    var box = b.closest('.space-notice');
    var key = box.getAttribute('data-key');
    var what = b.getAttribute('data-act');
    var n = stats.notices.filter(function (x) { return x.kind + ':' + (x.disk || '') === key; })[0];
    b.setAttribute('aria-disabled', 'true');
    b.setAttribute('aria-busy', 'true');
    function done() { b.removeAttribute('aria-disabled'); b.removeAttribute('aria-busy'); }
    if (what === 'seen') {
      told[key] = 'gone';
      closeNotice(box);
      MM.api.post('/api/eviction/upgrade-notice/seen').catch(function () {});
      return;
    }
    if (!n) { done(); return; }
    var url = what === 'allow' ? '/api/eviction/allow' : '/api/eviction/check-again';
    MM.api.post(url, { disk_key: n.disk, seen: n.seen }).then(function (data) {
      // The notice answered is gone from the server: one like it that comes after is new.
      stats.notices = stats.notices.filter(function (x) { return x.kind + ':' + (x.disk || '') !== key; });
      told[key] = what === 'allow'
        ? { look: 'ok', icon: 'i-circle-check', head: 'Allowed ' + nb(data.allowed_gb + ' GB') + ' more today on ' + (n.name || n.disk) + '.',
          rest: n.title ? ' ' + nbTitle(n.title) + ' carries on, and room is made for it as it arrives.' : '' }
        : { look: 'ok', icon: 'i-circle-check', head: (n.name || n.disk) + ' is fine again.',
          rest: data.rise_bytes > 0 ? ' Its free space rose by the ' + nb(size(data.rise_bytes)) + ', so eviction carries on there.' : ' Eviction carries on there.' };
      live.textContent = told[key].head;
      renderNotices();
      refreshQuietly();
    }, function (err) {
      done();
      if (err && err.error === 'limit_changed') {
        if (err.data.held) {
          var gb = err.data.seen.allow_gb;
          Object.assign(n, { seen: err.data.seen, allow_gb: gb, allow_bytes: gb * GIB });
          core.toast(err.message, { variant: 'info' });
        } else {
          stats.notices = stats.notices.filter(function (x) { return x.kind + ':' + (x.disk || '') !== key; });
          told[key] = { look: 'ok', icon: 'i-circle-check', head: (n.name || n.disk) + ' is not held any more.', rest: ' ' + err.message };
          live.textContent = told[key].head;
        }
        renderNotices();
        refreshQuietly();
        return;
      }
      if (err && err.status === 409) {
        core.toast(what === 'allow' ? 'The daily limit is off, so nothing needs allowing.' : (n.name || n.disk) + ' is not stopped any more.', { variant: 'info' });
        refreshQuietly();
        return;
      }
      core.toast(err && err.status === 404 ? (n.name || n.disk) + ' is no longer one of the library’s disks.'
        : MM.api.messageOf(err, what === 'allow' ? 'Couldn’t allow more. Try again.' : 'Couldn’t check the disk. Try again.'), { variant: 'error' });
    });
  }

  root.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('.space-notice [data-act]');
    if (b) act(b);
  });

  function renderNotices() {
    toArray(root.querySelectorAll('.space-notices')).forEach(function (box) { syncNotices(box, box.getAttribute('data-where')); });
  }

  /* ── Storage ── */

  var storageShape = ''; // what the drawing was built for; figures move within it
  var Z = {}; // the parts of the drawing

  function renderStorage() {
    var pane = panes.storage;
    if (!stats || failed.stats) {
      if (!failed.stats || storageShape === 'failed') return;
      storageShape = 'failed';
      redraw(pane, function () { pane.append(failure('Couldn’t load storage.', tryAgain)); });
      return;
    }
    var s = stats.storage;
    var shape = JSON.stringify([stats.show_storage, s.readable, s.configured, ORDER.map(function (k) { return !!s.kinds[k]; }),
      s.readable ? barKinds() : [], s.disks.map(function (d) { return d.key; }), !!stats.last_evicted, s.free_bytes > 0]);
    if (shape !== storageShape) {
      storageShape = shape;
      redraw(pane, drawStorage);
    } else if (Z.notes) {
      syncNotices(Z.notes, 'storage');
    }
    figures();
  }

  function drawStorage() {
    var pane = panes.storage;
    var s = stats.storage;
    Z = { segs: [] };
    if (!stats.show_storage) {
      pane.append(empty('i-plug', 'Connect Plex to get started', 'Then this shows how full your disks are.', ['Set up Plex', '/setup/plex']));
      return;
    }
    var body = Z.body = el('div', 'space-body');
    pane.append(body);
    Z.notes = notices('storage');
    body.append(Z.notes);
    syncNotices(Z.notes, 'storage');
    if (!s.readable) {
      var sayBox = el('div', 'space-say');
      if (noPaths()) {
        var set = el('a', 'btn btn--secondary', 'Set library paths in Settings');
        set.href = '/settings#setg-libraries';
        body.append(add(sayBox, el('b', '', 'No library paths are set.'),
          el('span', '', 'Free space is unknown until a library path is set.'), set));
      } else {
        var retry = button('btn btn--secondary', 'Try again', tryAgain);
        retry.prepend(MM.dom.icon('i-rotate-right'));
        body.append(add(sayBox, el('b', '', 'Can’t read the disks right now.'),
          el('span', '', 'Free space is unknown until the disks answer.'), retry));
      }
      return;
    }
    // The figure: the whole, or the kind that is open.
    var fig = Z.fig = el('div', 'space-fig');
    var all = Z.figAll = el('div', 'space-fig__one is-on');
    var n = el('div', 'space-fig__n');
    Z.avail = el('span', 'space-count');
    Z.of = el('small');
    add(n, Z.avail, Z.of);
    Z.figLine = el('p', 'space-fig__line');
    add(all, n, Z.figLine);
    var one = Z.figKind = el('div', 'space-fig__one');
    one.setAttribute('aria-hidden', 'true');
    var n2 = el('div', 'space-fig__n');
    Z.kindN = el('span', 'space-count');
    Z.kindName = el('small');
    add(n2, el('span', 'space-dot'), Z.kindN, Z.kindName);
    Z.kindLine = el('p', 'space-fig__line');
    add(one, n2, Z.kindLine);
    add(body, add(fig, all, one));
    drawBar(body);
    body.append(drawStats());
    Z.stage = el('div', 'space-stage');
    Z.stage.id = 'space-stage';
    body.append(Z.stage);
    var was = drill && (drill === 'other' || heavy[drill]) ? drill : null;
    drill = null;
    Z.stage.append(was ? kindLayer(was) : allLayer());
    if (was) openKind(was, true);
  }

  function drawBar(body) {
    var s = stats.storage;
    var bar = Z.bar = el('div', 'space-bar');
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', 'Disk space by kind');
    var track = el('div', 'space-bar__track');
    bar.append(track);
    bar.addEventListener('click', pressBar, true);
    // Free is left out at 0, as an outline with nothing in it would read as a stub.
    barKinds().concat(s.free_bytes > 0 ? ['free'] : []).forEach(function (k, i, list) {
      var cls = 'space-seg space-seg--' + k + ' space-c--' + (k === 'movie' ? 'movies' : k) + (i === 0 ? ' space-seg--first' : '') + (i === list.length - 1 ? ' space-seg--last' : '');
      var b;
      if (k === 'free') {
        // Free is only drawn: there is nothing behind it to open.
        b = el('span', cls);
        b.setAttribute('role', 'img');
      } else {
        b = el('button', cls);
        b.type = 'button';
        b.setAttribute('aria-controls', 'space-stage');
        b.setAttribute('aria-expanded', 'false');
        var room = el('i', 'space-seg__room space-hatch');
        room.setAttribute('aria-hidden', 'true');
        b.append(room);
        b.addEventListener('click', function () { openKind(drill === k ? null : k); });
      }
      b.setAttribute('data-k', k);
      Z.segs.push(b);
      track.append(b);
    });
    body.append(bar);
  }

  /* The kinds the bar draws: those with a size on a disk that can be read, the disks the total is of. */
  function barKinds() {
    var s = stats.storage;
    return ORDER.filter(function (k) {
      var kind = s.kinds[k];
      if (!kind || !(kind.size_bytes > 0)) return false;
      var on = (kind.disks || []).map(diskOf).filter(Boolean);
      return !on.length || on.some(function (d) { return d.readable; });
    });
  }

  /* A press by a pointer goes to the part under it, a part thinner than a finger taking the 44px
     round its middle: so a press above or below the track, or on the edge of a thin part's
     neighbour, still opens it. A key's press is the focused part's own. */
  function pressBar(e) {
    if (!e.detail) return;
    var to = null;
    var best = Infinity;
    Z.segs.forEach(function (b) {
      if (b.tagName !== 'BUTTON') return;
      var r = b.getBoundingClientRect();
      var reach = Math.max(r.width + 3, 44) / 2;
      if (Math.abs(e.clientX - (r.left + r.width / 2)) <= reach && r.width < best) { to = b; best = r.width; }
    });
    var from = e.target.closest ? e.target.closest('.space-seg') : null;
    if (to === from) return;
    e.stopPropagation();
    if (to) to.click();
  }

  function drawStats() {
    var box = el('div', 'space-stats');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'What the disks hold');
    Z.stat = {};
    [['stays', 'Stays', 'space-sw'], ['room', 'Reclaimable', 'space-sw space-hatch'], ['free', 'Free', 'space-sw space-sw--free']].forEach(function (p) {
      var st = p[0] === 'free' ? el('div', 'space-stat') : el('button', 'space-stat');
      if (p[0] !== 'free') st.type = 'button';
      st.setAttribute('data-part', p[0]);
      var k = el('span', 'space-stat__k');
      add(k, el('i', p[2]), text(p[1]));
      var v = el('span', 'space-count');
      var cap = el('small');
      add(st, k, add(el('b'), v), cap);
      if (p[0] === 'room') st.append(MM.dom.icon('i-chevron-right'));
      if (p[0] !== 'free') {
        var clear = MM.dom.icon('i-xmark');
        clear.classList.add('space-stat__clear');
        st.append(clear);
      }
      Z.stat[p[0]] = { box: st, v: v, cap: cap };
      box.append(st);
    });
    return box;
  }

  function figLine() {
    var s = stats.storage;
    if (stats.mode === 'off') return 'Only what is free now: with automatic eviction off, nothing is evicted.';
    if (!s.configured) return 'All of it is free space: give each library a folder in Settings and mediaman can tell what is reclaimable.';
    var short = s.short_of_keep_free_bytes || 0;
    var room = s.reclaimable_bytes;
    var above = s.above_keep_free_bytes;
    var keeps = s.disks.length > 1 ? 'what each disk keeps' : nb(size(s.keep_free_bytes));
    // A part that is nothing is said in words, never as "0 GB".
    if (blind()) return 'Free space is known, but what is reclaimable is not: no disk could be read.';
    var total = above + room - short;
    var f = frame(total);
    var roomT = nb(size(room));
    var per = function (t) { return shownBytes(t) / f.u.div; };
    var head;
    if (short && room) {
      var shortT = above ? fit(f, short / f.u.div, short) : fit(f, per(roomT) - f.whole, short);
      head = (above ? fit(f, f.whole + per(shortT) - per(roomT), above) + ' spare, plus ' : '') +
        roomT + ' reclaimable, less ' + shortT + ' to reach ' + keeps + ' free';
    } else if (short) {
      head = nb(size(short)) + ' short of ' + keeps + ' free, and nothing is reclaimable';
    } else if (above && room) {
      head = fit(f, f.whole - per(roomT), above) + ' spare, plus ' + roomT + ' reclaimable';
    } else if (room) {
      head = roomT + ' reclaimable; nothing is spare';
    } else {
      head = above ? nb(size(above)) + ' spare; nothing is reclaimable' : 'Nothing is spare, and nothing is reclaimable';
    }
    var h = heldDisks();
    if (!h.length) return head + '.';
    var others = s.disks.length - h.length;
    var paths = h.map(function (d) { return d.path; }).join(' and ');
    var limited = h.filter(function (d) { return d.held_by === 'limit'; }).length;
    return head + (others ? ' on the other ' + (others === 1 ? 'disk' : 'disks') : '') + '. ' + paths + (h.length === 1 ? ' does' : ' do') +
      ' not count while eviction is ' + (limited === h.length ? 'held there by today’s limit.' : limited ? 'stopped or held there.' : 'stopped there.');
  }

  /* What eviction is on the disks left out: " held", " stopped" or, some each way, " stopped or held". */
  function heldWord(h) {
    var limited = h.filter(function (d) { return d.held_by === 'limit'; }).length;
    return limited === h.length ? ' held' : limited ? ' stopped or held' : ' stopped';
  }

  function subOf(k) {
    var kind = stats.storage.kinds[k];
    if (k === 'other') return 'Not part of any title';
    // Titles are counted by the disks they are on, and no folder says which those are.
    if (!stats.storage.configured) return 'No folder set';
    if (!kind.titles) return 'No ' + KINDS[k].unit + 's yet';
    return plural(kind.titles, KINDS[k].unit) + (kind.kept ? '\u00a0·\u00a0' + kind.kept + ' kept' : '');
  }

  function roomWords(k) {
    var key = roomKey(k);
    var kind = stats.storage.kinds[k];
    if (unread(k)) return 'not in the total';
    if (key === 'none') return 'none reclaimable';
    if (key === 'stopped') return 'eviction stopped';
    if (key === 'limit') return 'held for today';
    return size(kind.reclaimable_bytes) + (key === 'idle' ? ' would be reclaimable' : ' reclaimable');
  }

  function keepsFree() {
    var disks = stats.storage.disks;
    // A disk that cannot be read says nothing of what it keeps free.
    var keeps = disks.filter(function (d) { return d.readable; }).map(function (d) { return d.keep_free_bytes; });
    if (idle()) return 'Nothing is held back now';
    if (!keeps.length) return 'Ready to use';
    var same = keeps.every(function (b) { return b === keeps[0]; });
    return same ? (disks.length > 1 ? 'Each disk keeps ' : 'The disk keeps ') + size(keeps[0]) + ' free' : 'Each disk keeps some free';
  }

  function allLayer() {
    var s = stats.storage;
    var l = el('div', 'space-layer');
    l.setAttribute('data-layer', 'all');
    var box = el('div', 'space-cats');
    Z.cat = {};
    ORDER.forEach(function (k) {
      if (!s.kinds[k]) return;
      var b = el('button', 'space-cat space-c--' + (k === 'movie' ? 'movies' : k));
      b.type = 'button';
      b.setAttribute('data-k', k);
      var words = el('span');
      var sub = el('small', '', subOf(k));
      add(words, el('b', '', KINDS[k].name), sub);
      var pics = el('span', 'space-peek');
      pics.setAttribute('data-k', k);
      var sz = el('span', 'space-cat__size');
      var v = el('span', 'space-count');
      var r = el('small', '', roomWords(k));
      add(sz, v, r);
      add(b, el('span', 'space-dot'), words, pics, sz, MM.dom.icon('i-chevron-right'));
      b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') openKind(k); });
      Z.cat[k] = { box: b, sub: sub, v: v, room: r };
      if (LISTED.indexOf(k) >= 0) peek(pics, k);
      box.append(b);
    });
    var free = el('div', 'space-cat space-c--free');
    free.setAttribute('data-k', 'free');
    var fw = el('span');
    Z.freeSub = el('small', '', keepsFree());
    add(fw, el('b', '', 'Free'), Z.freeSub);
    var fs = el('span', 'space-cat__size');
    Z.freeV = el('span', 'space-count');
    Z.freePct = el('small');
    add(fs, Z.freeV, Z.freePct);
    add(free, el('span', 'space-dot'), fw, el('span', 'space-peek'), fs, el('span'));
    box.append(free);
    l.append(box);
    if (s.disks.length) {
      var list = el('ul', 'space-disks');
      Z.disk = {};
      s.disks.forEach(function (d) {
        var li = el('li', 'space-disk');
        li.setAttribute('data-disk', d.key);
        var line = el('div', 'space-disk__line');
        var path = el('span', 'space-disk__path', d.path);
        path.title = d.path;
        var words2 = el('span', 'space-disk__free');
        add(line, path, words2);
        var bar = el('div', 'space-disk__bar');
        var st = el('i', 'space-disk__part space-disk__part--stays');
        var rm = el('i', 'space-disk__part space-disk__part--room space-hatch');
        add(bar, st, rm);
        list.append(add(li, line, bar));
        Z.disk[d.key] = { li: li, words: words2, stays: st, room: rm };
      });
      add(l, el('h3', 'space-sub', 'Disks'), list);
    }
    if (stats.last_evicted) {
      Z.after = el('span');
      var more = el('button', 'space-after');
      more.type = 'button';
      add(more, MM.dom.icon('i-clock-regular'), Z.after, MM.dom.icon('i-chevron-right'));
      more.addEventListener('click', function () { chooseTab('evicted', true); });
      l.append(more);
    }
    return l;
  }

  function lastWords() {
    var e = stats.last_evicted;
    var why = e.for_title ? ', to make room for ' + e.for_title
      : e.keep_free_disk ? ', to keep ' + (e.keep_free_bytes ? size(e.keep_free_bytes) + ' free' : 'space free') : '';
    return 'Last evicted ' + atOf(e.at) + ': ' + e.title + why;
  }

  function peek(box, k) {
    var got = heavy[k];
    if (!box || box.firstChild || !got || got.state !== 'ok') return;
    got.items.slice(0, 3).forEach(function (item, i) {
      var p = poster(item.poster_url, item);
      p.setAttribute('data-tint', String(i));
      box.append(p);
    });
    anim(box, [{ opacity: 0 }, { opacity: 1 }], dur());
  }

  /* The kind's heaviest titles came, or could not be had. */
  function heavyCame(k) {
    if (!isOpen || !Z.stage || !Z.stage.isConnected) return;
    if (drill === k) {
      var layer = Z.stage.querySelector('.space-layer:not(.is-off)');
      if (layer && !layer.classList.contains('is-swap') && patchHeavy(layer, k)) return;
      var back = layer && layer.contains(document.activeElement);
      swapLayer(kindLayer(k), 0);
      if (back) focusBack();
    } else if (!drill) {
      peek(Z.stage.querySelector('.space-layer:not(.is-off) .space-peek[data-k="' + k + '"]'), k);
    }
  }

  function focusBack() {
    var b = Z.stage.querySelector('.space-layer:not(.is-off) .space-back');
    if (b) b.focus({ preventScroll: true });
  }

  /* The title beside a row that goes, not one that goes too (*gone*): where its focus passes on to. */
  function keyBeside(slot, gone) {
    function find(way) {
      var x = slot[way];
      while (x && (x.__going || !x.__key || gone.indexOf(x) >= 0)) x = x[way];
      return x && x.__key;
    }
    return find('nextElementSibling') || find('previousElementSibling');
  }

  /* The focus to the row of the title *key*, or to the list's heading where there is none. */
  function focusTitle(key) {
    var slot = toArray(Z.stage.querySelectorAll('.space-layer:not(.is-off) .space-heavy__slot'))
      .filter(function (x) { return key && x.__key === key && !x.__going; })[0];
    if (slot) slot.querySelector('.space-heavy__row').focus({ preventScroll: true });
    else focusBack();
  }

  function backLine(l, words) {
    var h = el('div', 'space-back-line');
    var b = button('space-back', '', function () { openKind(null); });
    b.append(MM.dom.icon('i-chevron-left'));
    b.setAttribute('aria-label', 'Back to all space');
    l.append(add(h, b, el('span', '', words)));
    return h;
  }

  var TAGS = {
    kept: ['Kept', 'space-tag--kept'], arrived_today: ['Arrived today', 'space-tag--kept'],
    not_reclaimable: ['Not reclaimable', 'space-tag--not'], reclaimable: ['Reclaimable', 'space-tag--room']
  };

  function whyWords(code) {
    return WHY[code] || (code === 'playing' ? 'Being watched now' : 'Can’t be downloaded again');
  }

  function heavyRow(k, item, max) {
    var a = item.ref ? titleLink(el('a', 'space-heavy__row'), item.ref, item.title) : el('div', 'space-heavy__row');
    a.classList.add(KINDS[k].cls);
    var sub = el('small');
    var tag = TAGS[item.tag] || TAGS.reclaimable;
    var stopped = item.tag === 'reclaimable' && (item.held || roomKey(k) === 'stopped' || roomKey(k) === 'limit');
    sub.append(el('span', 'space-tag ' + tag[1], stopped ? 'Reclaimable, stopped' : tag[0]));
    var bits = [];
    if (item.seasons) bits.push(plural(item.seasons, 'season'));
    if (item.tag === 'arrived_today') bits.push('Stays at least a day');
    else if (item.tag === 'not_reclaimable') bits.push(whyWords(item.why));
    else bits.push(item.last_watched_at ? 'Watched ' + ago(item.last_watched_at) : 'Never watched');
    bits.forEach(function (b) { add(sub, el('span', '', b)); });
    var line = el('span', 'space-line');
    var fill = el('span', 'space-line__fill' + (item.tag === 'reclaimable' && !stopped ? ' space-hatch' : ''));
    fill.style.setProperty('--share', max ? item.size_bytes / max : 0);
    line.append(fill);
    // The size stands beside the title only, so the line under it and the bar run on under the size.
    return add(a, poster(item.poster_url, item), el('b', '', item.title), el('span', 'space-heavy__size', size(item.size_bytes)), sub, line);
  }

  function keyOf(item) { return String(item.media_item_id); }

  /* A title's place in the list: its row, and for one that can go, a Delete beside it. */
  function heavySlot(k, item, max, i) {
    var slot = el('li', 'space-heavy__slot');
    slot.style.setProperty('--i', i);
    slot.__key = keyOf(item);
    slot.__json = JSON.stringify(item);
    slot.__ids = item.media_ids || [];
    slot.append(heavyRow(k, item, max));
    if (item.tag !== 'kept' && (item.media_ids || []).length) {
      var del = el('button', 'space-heavy__del');
      del.type = 'button';
      del.setAttribute('aria-label', 'Delete ' + item.title);
      del.title = 'Delete';
      del.append(MM.dom.icon('i-trash'));
      del.addEventListener('click', function () { askDelete(k, item, slot); });
      slot.append(del);
      slot.classList.add('can-delete');
    }
    return slot;
  }

  function cutWords(k) {
    if (!cutting(k)) return 'Heaviest first';
    return pinned === 'room' ? 'Reclaimable, heaviest first' : 'Staying, heaviest first';
  }

  function noneWords(k) {
    var unit = KINDS[k].unit + 's';
    if (!cutting(k)) return 'No ' + unit + ' in the library yet.';
    return pinned === 'room' ? 'No ' + unit + ' are reclaimable now.' : 'Every one of these ' + unit + ' is reclaimable.';
  }

  /* A place that goes closes up, and one that comes opens, so the rest slide to where they belong. */
  function slotLeaves(slot, fn) {
    slot.__going = true;
    slot.inert = true;
    var h = slot.offsetHeight;
    slot.classList.add('is-moving');
    after(anim(slot, [
      { height: h + 'px', opacity: 1, transform: 'none' },
      { opacity: 0, transform: 'scale(.98)', offset: 0.45 },
      { height: '0px', opacity: 0, transform: 'scale(.98)' }
    ], slow() + 60, { easing: core.token('--ease-push', 'ease-in-out') }), function () { slot.remove(); if (fn) fn(); });
  }

  function slotComes(slot, delay) {
    var h = slot.offsetHeight;
    slot.classList.add('is-moving');
    after(anim(slot, [
      { height: '0px', opacity: 0, transform: 'translateY(4px)' },
      { height: h + 'px', opacity: 0, transform: 'translateY(4px)', offset: 0.5 },
      { height: h + 'px', opacity: 1, transform: 'none' }
    ], slow() + 120, { delay: delay, fill: 'backwards', easing: core.token('--ease-out', 'ease-out') }), function () { slot.classList.remove('is-moving'); });
  }

  /* The link past the heaviest to all of a kind's titles, counting what there are now. */
  function syncAll(l, k) {
    var got = heavy[k];
    var total = got && got.state === 'ok' ? got.titles : stats.storage.kinds[k].titles;
    var all = l.querySelector('.space-all');
    var words = 'See all ' + total + ' by size';
    if (total <= HEAVIEST) {
      if (!all) return;
      var held = all.contains(document.activeElement);
      all.remove();
      if (held) focusBack();
    } else if (all) {
      if (all.firstChild.textContent !== words) say(all.firstChild, words);
    } else {
      all = el('a', 'space-all');
      all.href = '/?all=library&type=' + KINDS[k].list + '&sort=size';
      l.querySelector('.space-back-line').append(add(all, el('span', '', words), MM.dom.icon('i-chevron-right')));
      if (going && going.href === all.href) all.setAttribute('aria-busy', 'true');
    }
  }

  /* The list brought to what it should show, in place: the titles that stay keep their rows, the
     rest close up and the new open where they belong. False when the order changed and the list
     has to be drawn again. */
  function patchHeavy(l, k) {
    var got = listOf(k);
    var list = l.querySelector('ol.space-heavy');
    if (!list || !got || got.state === 'failed') return false;
    var head = l.querySelector('.space-back-line > span');
    if (head && head.textContent !== cutWords(k)) roll(head, cutWords(k));
    syncAll(l, k);
    if (got.state === 'loading') {
      list.classList.add('is-waiting');
      list.setAttribute('aria-busy', 'true');
      return true;
    }
    var slots = toArray(list.children).filter(function (x) { return x.__key && !x.__going; });
    var by = {};
    slots.forEach(function (x) { by[x.__key] = x; });
    var want = got.items.map(keyOf);
    var stayed = slots.map(function (x) { return x.__key; }).filter(function (key) { return want.indexOf(key) >= 0; });
    if (stayed.join('|') !== want.filter(function (key) { return by[key]; }).join('|')) return false;
    list.classList.remove('is-in', 'is-waiting');
    list.removeAttribute('aria-busy');
    var gone = slots.filter(function (x) { return want.indexOf(x.__key) < 0; });
    var left = gone.filter(function (x) { return x.contains(document.activeElement); })[0];
    var beside = left && keyBeside(left, gone);
    gone.forEach(function (x) { slotLeaves(x); });
    var max = (got.items[0] || {}).size_bytes || 0;
    var prev = null;
    var n = 0;
    got.items.forEach(function (item, i) {
      var x = by[keyOf(item)];
      var json = JSON.stringify(item);
      if (x && x.__json !== json && !x.classList.contains('is-deleting')) {
        var fresh = heavySlot(k, item, max, i);
        var held = x.contains(document.activeElement);
        list.replaceChild(fresh, x);
        if (held) fresh.querySelector('.space-heavy__row').focus({ preventScroll: true });
        x = fresh;
      } else if (x) {
        x.style.setProperty('--i', i);
        // Each share is of the heaviest shown, so the lines grow or shrink to the new first.
        var fill = x.querySelector('.space-line__fill');
        if (fill) fill.style.setProperty('--share', max ? item.size_bytes / max : 0);
      } else {
        x = heavySlot(k, item, max, i);
        list.insertBefore(x, prev ? prev.nextSibling : list.firstChild);
        slotComes(x, (gone.length ? 90 : 0) + n++ * 28);
      }
      prev = x;
    });
    if (left) focusTitle(beside);
    var none = l.querySelector('.space-heavy__none');
    if (!got.items.length && !none) {
      none = el('p', 'space-heavy__none', noneWords(k));
      list.after(none);
      anim(none, [{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], dur(), { delay: 120, fill: 'backwards' });
    } else if (got.items.length && none) {
      none.remove();
    } else if (none && none.textContent !== noneWords(k)) {
      say(none, noneWords(k));
    }
    return true;
  }

  function deleteBody(item) {
    var what = item.seasons > 1 ? 'all ' + item.seasons + ' seasons of the show and their '
      : item.seasons ? 'the show and its ' : 'the film and its ';
    return 'This deletes ' + what + size(item.size_bytes) + ' of files. It can’t be undone.';
  }

  function adminSays(phase, id) {
    document.dispatchEvent(new CustomEvent('mm:watch-admin', { detail: { phase: phase, action: 'delete', id: String(id) }, bubbles: true }));
  }

  var DELETE_PASSWORD = {
    title: 'Confirm it’s you',
    descText: 'Enter your mediaman password to go on deleting.',
    confirmLabel: 'Confirm & delete',
    confirmVariant: 'danger'
  };

  /* The password prompt or the second yes was turned down: nothing was deleted, and nothing is wrong. */
  function backedOut(err) {
    return !!err && (err.error === 'reauth_cancelled' || err.error === 'delete_declined');
  }

  /* One request deletes the title: the first of its seasons by the address, the rest in the body, so
     a show counts once against the day's limits; *whole* says the show is meant, not its seasons, so
     none that comes later is fetched. A few deletes in a day ask for the password again,
     and a title that plays now is deleted only after a second yes. *shown* is what the question
     named: the server deletes nothing once any of it is otherwise. */
  function postDelete(ids, whole, shown) {
    var url = '/api/media/' + encodeURIComponent(ids[0]) + '/delete';
    var more = ids.slice(1).map(String);
    function send(playing) {
      var body = { shown: shown };
      if (more.length) body.seasons = more;
      if (whole) body.whole_show = true;
      if (playing) body.even_if_playing = true;
      var go = function () { return MM.api.post(url, body); };
      return MM.reauth ? MM.reauth.run(go, DELETE_PASSWORD) : go();
    }
    return send(false).catch(function (err) {
      if (!err || err.error !== 'playing') throw err;
      return window.UIFeedback.confirm({
        title: err.data && err.data.plex_unreadable ? 'Couldn’t check Plex' : 'Playing now',
        body: MM.api.messageOf(err, 'It is playing now. Delete it anyway?'),
        confirmLabel: 'Delete anyway',
        confirmVariant: 'danger'
      }).then(function (ok) {
        if (!ok) throw new MM.api.APIError('delete_declined', 'Declined', 0);
        return send(true);
      });
    });
  }

  /* What a Delete of *item* would take, read now: its row may be older than the library.
     Rejects when that cannot be had in time. */
  function readQuestion(item) {
    var of = item.show_rating_key ? 'show=' + encodeURIComponent(item.show_rating_key)
      : 'media_id=' + encodeURIComponent(item.media_ids[0]);
    return new Promise(function (resolve, reject) {
      var late = setTimeout(reject, ASK_MS);
      MM.api.get('/api/dashboard/delete-question?' + of).then(function (data) {
        clearTimeout(late);
        resolve(data.items);
      }, function (err) { clearTimeout(late); reject(err); });
    });
  }

  /* Says by a title's row why nothing was asked; with no *words*, the row's own line is back. */
  function rowSays(slot, words) {
    var line = slot.querySelector('small');
    if (line.__own) {
      line.textContent = '';
      line.__own.forEach(function (n) { line.append(n); });
      line.__own = null;
    }
    if (!words) return;
    line.__own = toArray(line.childNodes);
    line.textContent = '';
    add(line, el('span', 'space-tag space-tag--not', 'Not deleted'), el('span', '', words));
    live.textContent = words;
  }

  function busyRow(slot, on) {
    slot.classList.toggle('is-deleting', on);
    if (on) slot.setAttribute('aria-busy', 'true');
    else slot.removeAttribute('aria-busy');
  }

  var asking = false; // a question before a delete is being read: one at a time

  /* An admin deletes a title from the list, after a yes: a show goes with all its seasons. The
     question names what the library holds as it is pressed, and the server deletes only that.
     The row waits dimmed while it goes, then closes up; the figures follow. */
  function askDelete(k, item, slot) {
    if (asking || slot.classList.contains('is-deleting')) return;
    var del = slot.querySelector('.space-heavy__del');
    asking = true;
    rowSays(slot, '');
    busyRow(slot, true);
    readQuestion(item).then(function (found) {
      asking = false;
      busyRow(slot, false);
      // Never a question over a panel or a list that has gone meanwhile.
      if (!isOpen || !slot.isConnected || slot.__going || slot.closest('[inert]')) return;
      if (!found.length) {
        rowSays(slot, 'No longer in the library');
        refreshQuietly();
        return;
      }
      confirmDelete(k, item, slot, del, found);
    }, function () {
      asking = false;
      busyRow(slot, false);
      rowSays(slot, 'Couldn’t check it. Try again.');
    });
  }

  function confirmDelete(k, item, slot, del, found) {
    var ids = found.map(function (f) { return f.id; });
    var shown = {};
    found.forEach(function (f) { shown[f.id] = { season: f.season, bytes: f.bytes }; });
    var seasons = found[0].season === null ? null : found.length;
    window.UIFeedback.confirm({
      title: 'Delete ' + item.title + '?',
      body: deleteBody({ seasons: seasons, size_bytes: found.reduce(function (sum, f) { return sum + f.bytes; }, 0) }),
      confirmLabel: 'Delete',
      confirmVariant: 'danger'
    }).then(function (ok) {
      if (!ok) { if (del && del.isConnected) del.focus({ preventScroll: true }); return; }
      /* The row may have been drawn again since it was pressed, even under another season's id:
         what is said goes to the one standing for the title now. */
      function standing() {
        var rows = toArray(panes.storage.querySelectorAll('.space-layer:not(.is-off) .space-heavy__slot'));
        slot = rows.filter(function (x) {
          return !x.__going && x.__ids.some(function (id) { return ids.indexOf(id) >= 0; });
        })[0] || slot;
        del = slot.querySelector('.space-heavy__del');
      }
      standing();
      busyRow(slot, true);
      ids.forEach(function (id) { adminSays('busy', id); });
      function leave() {
        standing();
        var list = slot.parentNode;
        ids.forEach(function (id) { adminSays('done', id); });
        forget(k, slot.__key);
        var lost = slot.contains(document.activeElement) || document.activeElement === document.body;
        var beside = keyBeside(slot, []);
        if (slot.isConnected && !slot.__going) slotLeaves(slot);
        if (lost && isOpen) focusTitle(beside);
        var layer = list && list.isConnected ? list.closest('.space-layer') : null;
        if (layer && drill === k) patchHeavy(layer, k);
      }
      postDelete(ids, seasons > 0, shown).then(function (data) {
        leave();
        core.sayDeleted(item.title, data);
      }, function (err) {
        // Of several seasons maybe only one is gone, so there the server’s list says what is left.
        var away = err && (err.error === 'already_deleted' || err.error === 'not_in_library');
        if (away && ids.length === 1) {
          leave();
          core.sayNotDeleted(item.title, err);
          return;
        }
        standing();
        // The seasons the server deleted before it stopped are not to be asked again.
        var gone = (err && err.data && err.data.deleted) || [];
        ids.forEach(function (id) { adminSays(gone.indexOf(String(id)) >= 0 ? 'done' : 'failed', id); });
        busyRow(slot, false);
        if (gone.length) forget(k, slot.__key);
        // Should the row go with the refresh, the focus passes on from it.
        if (del && del.isConnected && (backedOut(err) || document.activeElement === document.body)) del.focus({ preventScroll: true });
        if (slot.isConnected && document.activeElement === document.body) slot.querySelector('.space-heavy__row').focus({ preventScroll: true });
        if (backedOut(err)) return;
        // It may be to delete again, and too small now to be among the heaviest.
        var rest = ids.filter(function (id) { return gone.indexOf(String(id)) < 0; })[0];
        if (rest !== undefined) (undone[k] = undone[k] || []).push(rest);
        core.sayNotDeleted(item.title, err, ids.length);
        refreshQuietly();
      });
    });
  }

  /* A title deleted from here leaves every list of its kind at once, so the next answer from the
     server only adds the title that moves up into its place. */
  function forget(k, key) {
    [heavy[k], (parts[k] || {}).stays, (parts[k] || {}).room].forEach(function (got) {
      if (got && got.state === 'ok') {
        got.items = got.items.filter(function (item) { return keyOf(item) !== key; });
        got.titles = Math.max(0, got.titles - 1);
      }
    });
  }

  function kindLayer(k) {
    var l = el('div', 'space-layer');
    l.setAttribute('data-layer', k);
    if (k === 'other') {
      backLine(l, 'Other');
      var o = el('div', 'space-other');
      add(o, el('b', '', size(stats.storage.kinds.other.size_bytes) + ' that belongs to no title'),
        text('Extras, subtitles and files Plex does not list. mediaman never evicts these, so none of it is reclaimable.'));
      l.append(o);
      return l;
    }
    var got = listOf(k);
    backLine(l, cutWords(k));
    syncAll(l, k);
    if (!got || got.state === 'loading') {
      var box = el('div', 'space-heavy');
      box.setAttribute('aria-busy', 'true');
      for (var i = 0; i < 7; i++) box.append(add(el('div', 'space-skel__heavy'), el('span', 'skel'), el('span', 'skel'), el('span', 'skel')));
      box.append(el('span', 'sr-only', 'Loading titles'));
      l.append(box);
      return l;
    }
    if (got.state === 'failed') {
      l.append(failure('Couldn’t load the titles.', function () {
        heavy[k] = { state: 'loading' };
        swapLayer(kindLayer(k), 0);
        focusBack();
        loadHeavy(k);
      }));
      return l;
    }
    var list = el('ol', 'space-heavy is-in');
    var max = (got.items[0] || {}).size_bytes || 0;
    got.items.forEach(function (item, i) { list.append(heavySlot(k, item, max, i)); });
    l.append(list);
    if (!got.items.length) l.append(el('p', 'space-heavy__none', noneWords(k)));
    return l;
  }

  /* The old layer goes first, then the new one comes: they never print over each other. */
  function swapLayer(next, dx) {
    var old = toArray(Z.stage.children).filter(function (x) { return !x.classList.contains('is-off'); });
    next.style.setProperty('--dx', dx);
    if (reduce() || !dx) {
      old.forEach(function (o) { o.remove(); });
      Z.stage.append(next);
      return;
    }
    next.classList.add('is-off');
    Z.stage.append(next);
    void next.offsetWidth;
    // In as soon as the old one's 100ms fade has ended: never over it, never a beat of nothing between.
    next.style.transitionDelay = '100ms';
    next.classList.remove('is-off');
    old.forEach(function (o) {
      o.style.setProperty('--dx', -dx);
      o.style.transitionDuration = '100ms';
      o.style.transitionDelay = '0ms';
      o.classList.add('is-off');
      o.inert = true;
    });
    // Both fades start in this one style pass, and each layer's next step waits on its own fade, not
    // on a clock: a slow frame can then never take the old layer away before the new one comes.
    faded(next, function () { next.style.transitionDelay = ''; });
    old.forEach(function (o) { faded(o, function () { o.remove(); }); });
  }

  /* *fn* once no transition of *node* is still to run; at once if none is. Looked for, not awaited:
     a transition seeked past its end while held can go without a finish or cancel event. */
  function faded(node, fn) {
    void getComputedStyle(node).opacity;
    (function look() {
      var live = node.getAnimations && node.getAnimations().some(function (a) {
        return a.transitionProperty && a.playState !== 'finished';
      });
      if (live) setTimeout(look, 50); else fn();
    })();
  }

  /* From one kind's titles to another's, in the layer that is there: the back arrow and its words
     stay, the count of the link rolls, the old rows go and then the new come, never in the same pixels. */
  function changeKind(next, k) {
    var cur = Z.stage.querySelector('.space-layer:not(.is-off)');
    // A change still on its way is finished where it stands, so each starts from a whole layer.
    if (cur && cur.__changeEnd) cur.__changeEnd();
    if (!cur || reduce() || !cur.animate) { swapLayer(next, 0); return; }
    var head = cur.firstElementChild;
    var neu = next.firstElementChild;
    var title = toArray(head.children).filter(function (c) { return c.tagName === 'SPAN'; })[0];
    var newTitle = toArray(neu.children).filter(function (c) { return c.tagName === 'SPAN'; })[0];
    roll(title, newTitle.textContent);
    var link = head.querySelector('.space-all');
    var fresh = neu.querySelector('.space-all');
    var drop = null;
    if (link && fresh) {
      link.setAttribute('href', fresh.getAttribute('href'));
      if (fresh.hasAttribute('aria-busy')) link.setAttribute('aria-busy', 'true'); else link.removeAttribute('aria-busy');
      roll(link.querySelector('span'), fresh.querySelector('span').textContent);
    } else if (link) {
      drop = link;
    } else if (fresh) {
      head.append(fresh);
      anim(fresh, [{ opacity: 0 }, { opacity: 1 }], dur(), { delay: 90, fill: 'backwards' });
    }
    var gone = toArray(cur.children).filter(function (c) { return c !== head; });
    var coming = toArray(next.children).filter(function (c) { return c !== neu; });
    // What goes leaves from the opacity it shows now, its rows held where they are.
    var from = gone.map(function (c) {
      var o = getComputedStyle(c).opacity;
      if (c.getAnimations) c.getAnimations({ subtree: true }).forEach(function (a) { if (a.effect && a.effect.target === c) a.cancel(); else a.pause(); });
      return o;
    });
    gone.forEach(function (c) { c.inert = true; });
    cur.classList.add('is-swap');
    coming.forEach(function (c) { cur.append(c); });
    cur.setAttribute('data-layer', k);
    var left = gone.length + coming.length + (drop ? 1 : 0);
    // Every step below belongs to this change: once it has ended, or a newer one has taken over, what
    // is left of them does nothing.
    function end() {
      cur.__changeEnd = null;
      if (drop) drop.remove();
      gone.forEach(function (c) { c.remove(); });
      cur.classList.remove('is-swap');
    }
    cur.__changeEnd = end;
    function one() { if (--left === 0 && cur.__changeEnd === end) end(); }
    if (drop) after(anim(drop, [{ opacity: 1 }, { opacity: 0 }], 90, { fill: 'forwards' }), one);
    gone.forEach(function (c, i) { after(anim(c, [{ opacity: from[i] }, { opacity: 0 }], 90, { easing: 'linear', fill: 'forwards' }), one); });
    coming.forEach(function (c) { after(anim(c, [{ opacity: 0 }, { opacity: 1 }], dur(), { delay: 90, fill: 'backwards' }), one); });
  }

  /* One kind opened: the bar keeps only it, the figures speak of it, and its heaviest titles
     come. *k* null: back to all of it. *quiet*: drawn as it was, nothing moves. */
  function openKind(k, quiet) {
    if (!Z.body || (k === drill && !quiet)) return;
    var was = drill;
    drill = k;
    pinned = '';
    lightPart('');
    if (k && LISTED.indexOf(k) >= 0 && !quiet) loadParts(k);
    stay();
    // A kind the bar does not draw (none of it on a disk that can be read) dims none of the rest.
    Z.bar.classList.toggle('has-active', Z.segs.some(function (b) { return b.getAttribute('data-k') === k; }));
    Z.segs.forEach(function (b) {
      var on = b.getAttribute('data-k') === k;
      b.classList.toggle('is-active', on);
      if (b.tagName === 'BUTTON') b.setAttribute('aria-expanded', on ? 'true' : 'false');
    });
    var figIn = k ? Z.figKind : Z.figAll;
    var figOut = k ? Z.figAll : Z.figKind;
    var gone = figOut;
    var tall = Z.fig.offsetHeight;
    if (k && was && !quiet) {
      // From one kind straight to another: what it said rolls away as the new words roll in.
      gone = Z.figKind.cloneNode(true);
      gone.removeAttribute('id');
      gone.setAttribute('aria-hidden', 'true');
      gone.inert = true;
      Z.fig.append(gone);
      kindFigure(k);
    } else {
      if (k) kindFigure(k);
      figOut.classList.remove('is-on');
      figIn.classList.add('is-on');
    }
    if (!quiet) {
      rollFigure(gone, figIn, gone !== figOut);
      // The clip takes the height of the figure that comes, with it, so what is below glides there.
      if (Z.fig.offsetHeight !== tall) anim(Z.fig, [{ height: tall + 'px' }, { height: Z.fig.offsetHeight + 'px' }], dur());
    }
    figOut.setAttribute('aria-hidden', 'true');
    figIn.setAttribute('aria-hidden', 'false');
    if (!quiet) {
      if (k && was) changeKind(kindLayer(k), k); else swapLayer(k ? kindLayer(k) : allLayer(), k ? 1 : -1);
    }
    figures(true);
    if (quiet) return;
    // The figure at the top is the subject: bring it back into view.
    if (panes.storage.scrollTop > 0) panes.storage.scrollTo({ top: 0, behavior: reduce() ? 'auto' : 'smooth' });
    var to = k ? Z.stage.querySelector('.space-layer:not(.is-off) .space-back')
      : Z.stage.querySelector('.space-layer:not(.is-off) .space-cat[data-k="' + was + '"]');
    if (to && document.activeElement && root.contains(document.activeElement)) to.focus({ preventScroll: true });
  }

  /* The figure that goes travels up out of the clip as the one that comes travels up into it, right
     under it. A roll that starts while one runs takes away the figure that was going at once and
     goes on from where the one that was coming stands, so the clip never holds more than two. */
  function rollFigure(gone, coming, temp) {
    var was = Z.roll;
    var y = was ? new DOMMatrix(getComputedStyle(was.coming).transform).m42 : 0;
    if (was) {
      was.runs.forEach(function (r) { r.onfinish = r.oncancel = null; r.cancel(); });
      if (was.temp && was.gone !== gone) was.gone.remove();
      Z.roll = null;
    }
    // The one going no longer sizes the clip: its own height is that of its words.
    var h = gone.scrollHeight;
    var opts = { duration: dur(), easing: core.token('--ease-out', 'ease-out') };
    // A copy that is going stays where it ended until it is taken away, so it is never seen back in place.
    var a = anim(gone, [{ transform: 'translateY(' + y + 'px)', opacity: 1 }, { transform: 'translateY(' + -h + 'px)', opacity: 1 }], opts.duration, temp ? Object.assign({ fill: 'forwards' }, opts) : opts);
    var b = anim(coming, [{ transform: 'translateY(' + (y + h) + 'px)' }, { transform: 'none' }], opts.duration, opts);
    if (!a && !b) { if (temp) gone.remove(); Z.fig.classList.remove('is-rolling'); return; }
    var roll = Z.roll = { gone: gone, coming: coming, temp: temp, runs: [a, b] };
    var left = 2;
    function done() {
      if (Z.roll !== roll || --left) return;
      Z.roll = null;
      if (temp) gone.remove();
      Z.fig.classList.remove('is-rolling');
    }
    Z.fig.classList.add('is-rolling');
    after(a, done);
    after(b, done);
  }

  function kindFigure(k) {
    Z.figKind.className = 'space-fig__one space-c--' + (k === 'movie' ? 'movies' : k) + (Z.figKind.classList.contains('is-on') ? ' is-on' : '');
    var kind = stats.storage.kinds[k];
    var line = k === 'other' ? 'Not part of any title\u00a0·\u00a0none of it is reclaimable' : subOf(k) + '\u00a0·\u00a0' + roomWords(k);
    Z.kindN.__bytes = kind.size_bytes;
    [[Z.kindN, size(kind.size_bytes)], [Z.kindName, KINDS[k].name], [Z.kindLine, line]].forEach(function (x) {
      if (x[0].textContent !== x[1]) { x[0].textContent = x[1]; x[0].__said = x[1]; }
    });
  }

  /* Pointing at Stays, Reclaimable or Free lights its part of every bar. On a touch screen a tap
     on Stays or Free lights it, and a second tap puts it out. */
  function lightPart(part) {
    if (!Z.body) return;
    if (part) Z.body.setAttribute('data-show', part); else Z.body.removeAttribute('data-show');
    toArray(Z.body.querySelectorAll('.space-stat')).forEach(function (st) { st.classList.toggle('is-shown', st.getAttribute('data-part') === part); });
  }

  // Free lights nothing when the bar has no Free part: every other part would only dim.
  function lights(st) { return st.getAttribute('data-part') !== 'free' || !!Z.bar.querySelector('.space-seg--free'); }

  panes.storage.addEventListener('pointerover', function (e) {
    if (e.pointerType === 'touch') return;
    var st = e.target.closest('.space-stat');
    if (st && lights(st)) lightPart(st.getAttribute('data-part'));
  });
  panes.storage.addEventListener('pointerout', function (e) {
    if (e.pointerType === 'touch') return;
    var st = e.target.closest('.space-stat');
    if (st && !st.contains(e.relatedTarget)) lightPart(pinned);
  });
  panes.storage.addEventListener('focusin', function (e) {
    var st = e.target.closest('.space-stat');
    if (st && lights(st)) lightPart(st.getAttribute('data-part'));
  });
  panes.storage.addEventListener('focusout', function (e) { if (e.target.closest('.space-stat')) lightPart(pinned); });
  panes.storage.addEventListener('click', function (e) {
    var st = e.target.closest('.space-stat');
    var part = st && st.getAttribute('data-part');
    if (st && st.classList.contains('is-none')) return;
    if (part === 'room' && !(drill && LISTED.indexOf(drill) >= 0)) {
      pinned = '';
      lightPart('');
      chooseTab('reclaimable', false);
      return;
    }
    if (st) {
      pinned = pinned === part ? '' : part;
      lightPart(pinned);
      if (drill && LISTED.indexOf(drill) >= 0) cutTo();
      return;
    }
    if (pinned && !cutting(drill) && !e.target.closest('.space-stats')) { pinned = ''; lightPart(''); }
  });

  /* The open kind's titles cut to the part chosen, or back to all of them. */
  function cutTo() {
    statRoles();
    var k = drill;
    if (cutting(k) && !(parts[k] && parts[k][pinned])) loadParts(k);
    var layer = Z.stage && Z.stage.querySelector('.space-layer:not(.is-off)');
    if (!layer || layer.getAttribute('data-layer') !== k || layer.classList.contains('is-swap')) return;
    if (!patchHeavy(layer, k)) swapLayer(kindLayer(k), 0);
  }

  /* What pressing Stays or Reclaimable does, said to a screen reader: in a kind, each cuts its list. */
  function statRoles() {
    if (!Z.stat) return;
    var inKind = !!drill && LISTED.indexOf(drill) >= 0;
    var unit = inKind ? KINDS[drill].unit + 's' : '';
    [['stays', 'Stays'], ['room', 'Reclaimable']].forEach(function (p) {
      var box = Z.stat[p[0]].box;
      box.classList.toggle('is-cut', inKind);
      box.setAttribute('aria-pressed', pinned === p[0] ? 'true' : 'false');
      box.setAttribute('aria-label', inKind ? p[1] + ': show only the ' + unit + ' that ' + (p[0] === 'room' ? 'are reclaimable' : 'stay')
        : p[0] === 'room' ? 'Reclaimable: see what would be evicted first' : 'Stays: light what stays on every bar');
    });
    if (!inKind) Z.stat.room.box.removeAttribute('aria-pressed');
  }

  /* Every figure, brought to what the server says; a size that changes counts to it. *swap*: a new
     subject (a kind opened or closed) rather than a new amount. */
  function figures(swap) {
    if (!Z.body || !Z.stat) return;
    statRoles();
    var s = stats.storage;
    var k = drill;
    var kind = k ? s.kinds[k] : null;
    countTo(Z.avail, s.available_bytes);
    Z.of.textContent = 'available of ' + size(s.total_bytes);
    say(Z.figLine, figLine());
    Z.fig.classList.toggle('is-fixed', stats.mode === 'off' || idle() || !s.configured);
    if (k && Z.figKind.classList.contains('is-on')) kindFigure(k);
    // A kind on a disk where eviction is stopped or held: what of it is reclaimable is not known now.
    var stopped = !!k && (roomKey(k) === 'stopped' || roomKey(k) === 'limit');
    var h = heldDisks();
    // What held or stopped disks would free, less what lies on a disk that cannot be read: that is
    // not in the total, so no part of the whole is said to be more than it.
    var heldBytes = Math.max(0, s.evictable_bytes - s.reclaimable_bytes - s.disks.reduce(function (n, d) {
      return n + (d.readable ? 0 : d.evictable_bytes || 0);
    }, 0));
    var unknown = !k && (!s.configured || !idle() && blind());
    var nothing = !k && !idle() && !unknown && !s.reclaimable_bytes && !(h.length && heldBytes);
    var none = k === 'other' || (!!kind && !kind.reclaimable_bytes && !stopped);
    var room = k ? kind.reclaimable_bytes || 0 : s.reclaimable_bytes;
    var st = Z.stat;
    var out = !!k && unread(k);
    st.stays.box.classList.toggle('is-dim', out);
    setStat(st.stays, out ? null : k ? kind.size_bytes - room : s.stays_bytes, swap);
    put(st.stays.cap, out ? 'not in the total' : k === 'other' ? 'never evicted' : stopped ? 'for now' : 'won’t be evicted', swap);
    st.room.box.classList.toggle('is-none', none || nothing);
    st.room.box.classList.toggle('is-dim', !none && !nothing && (unknown || stopped || idle() || (!k && h.length > 0)));
    setStat(st.room, none || stopped || nothing || unknown ? null : room, swap);
    (swap ? roll : say)(st.room.cap, none ? 'none of it' : unknown ? 'not checked' : nothing ? 'nothing to reclaim' : idle() ? 'with eviction on'
      : k && roomKey(k) === 'stopped' ? 'eviction stopped' : k && roomKey(k) === 'limit' ? 'held for today'
      : !k && h.length && heldBytes ? size(heldBytes) + heldWord(h)
      : 'evicted if needed');
    // With no Free part in the bar there is nothing to light, so a pin on it ends with it.
    var noFree = !(s.free_bytes > 0);
    if (noFree && pinned === 'free') { pinned = ''; lightPart(''); }
    st.free.box.classList.toggle('is-none', !!k || noFree);
    setStat(st.free, k ? null : s.free_bytes, swap);
    // What was removed and is still on the disk is in none of the three.
    put(st.free.cap, k ? 'not part of it' : s.leaving_bytes ? size(s.leaving_bytes) + ' more on its way' : 'empty now', swap);
    // The bar: each kind's share, its hatched part what is reclaimable.
    var total = s.total_bytes || 1;
    Z.segs.forEach(function (b) {
      var key = b.getAttribute('data-k');
      if (key === 'free') {
        b.style.setProperty('--v', s.free_bytes / total * 1000);
        b.setAttribute('aria-label', 'Free: ' + size(s.free_bytes));
        return;
      }
      var kd = s.kinds[key];
      b.style.setProperty('--v', kd.size_bytes / total * 1000);
      b.style.setProperty('--part', kd.size_bytes ? (kd.reclaimable_bytes || 0) / kd.size_bytes : 0);
      b.setAttribute('aria-label', KINDS[key].name + ': ' + size(kd.size_bytes) + (kd.reclaimable_bytes ? ', ' + size(kd.reclaimable_bytes) + ' reclaimable' : ''));
    });
    if (Z.cat) {
      Object.keys(Z.cat).forEach(function (key) {
        var c = Z.cat[key];
        if (!c.v.isConnected) return;
        countTo(c.v, s.kinds[key].size_bytes);
        // A kind with no titles has nothing to open.
        if (LISTED.indexOf(key) >= 0 && !s.kinds[key].titles) c.box.setAttribute('aria-disabled', 'true'); else c.box.removeAttribute('aria-disabled');
        // Nothing of it, or none of it in the total: drawn quieter than a kind that fills a part.
        c.box.classList.toggle('is-empty', !s.kinds[key].size_bytes);
        c.box.classList.toggle('is-unread', unread(key));
        say(c.sub, subOf(key));
        say(c.room, roomWords(key));
      });
    }
    if (Z.freeV && Z.freeV.isConnected) {
      countTo(Z.freeV, s.free_bytes);
      var pct = s.free_bytes / total * 100;
      Z.freePct.textContent = !s.free_bytes ? '0%' : pct < 0.1 ? 'under 0.1%' : pct.toFixed(1) + '%';
      say(Z.freeSub, keepsFree());
    }
    if (Z.disk) {
      s.disks.forEach(function (d) {
        var z = Z.disk[d.key];
        if (!z || !z.li.isConnected) return;
        var r = idle() || d.held_by ? 0 : d.reclaimable_bytes;
        z.li.classList.toggle('space-disk--held', !!d.held_by && d.held_by !== 'limit');
        z.stays.style.setProperty('--w', d.readable ? Math.max(0, 1 - (d.free_bytes + r) / (d.total_bytes || 1)) : 0);
        z.room.style.setProperty('--w', r / (d.total_bytes || 1));
        say(z.words, diskWords(d, true));
      });
    }
    if (Z.after && Z.after.isConnected && stats.last_evicted) say(Z.after, lastWords());
  }

  function setStat(st, bytes, swap) {
    if (bytes === null) {
      if (st.v.__run) cancelAnimationFrame(st.v.__run);
      put(st.v, '—', swap);
      st.v.__bytes = undefined;
      return;
    }
    if (swap && st.v.__bytes !== undefined && st.v.__bytes !== bytes) {
      // A new subject, not a new amount: the old figure rolls out as the new one rolls in.
      if (st.v.__run) cancelAnimationFrame(st.v.__run);
      st.v.__bytes = bytes;
      roll(st.v, size(bytes));
      return;
    }
    if (st.v.__bytes === undefined && st.v.textContent === '—') {
      st.v.__bytes = bytes;
      put(st.v, size(bytes), swap);
      return;
    }
    countTo(st.v, bytes);
  }

  /* A disk's line, the same on the Storage and Reclaimable tabs: free first, then reclaimable. *strong*: the figure stands out. */
  function diskWords(d, strong) {
    var box = el('span');
    if (d.readable === false) return 'can’t be read';
    var line = size(d.free_bytes) + ' free';
    if (d.held_by === 'limit') return line + '\u00a0·\u00a0eviction held for today';
    if (d.held_by) return line + '\u00a0·\u00a0eviction stopped';
    if (!d.reclaimable_bytes) return line + '\u00a0·\u00a0nothing reclaimable';
    if (idle()) return line + '\u00a0·\u00a0' + size(d.reclaimable_bytes) + ' would be reclaimable';
    add(box, text(line + '\u00a0·\u00a0'), el(strong ? 'b' : 'span', '', size(d.reclaimable_bytes)), text(' reclaimable'));
    return box;
  }

  /* ── Reclaimable: each disk's line, the longest untouched first ── */

  var reclShape = '';

  function renderReclaimable() {
    var pane = panes.reclaimable;
    if (!stats || !recl) {
      if (!(failed.stats || failed.recl) || reclShape === 'failed') return;
      reclShape = 'failed';
      redraw(pane, function () { pane.append(failure('Couldn’t load what is reclaimable.', tryAgain)); });
      return;
    }
    var shape = JSON.stringify([recl.disks.map(function (d) { return [d.key, d.items.length ? '' : noLineWords(d.key)]; }), recl.not_reclaimable.length > 0, stats.mode, recl.summary.titles > 0]);
    if (shape !== reclShape) {
      reclShape = shape;
      redraw(pane, drawReclaimable, function () { return pane.querySelector('.space-list-head__title'); });
      return;
    }
    syncNotices(pane.querySelector('.space-notices'), 'reclaimable');
    reclHead();
    recl.disks.forEach(function (d) { syncLine(d); });
  }

  /* Why a disk has no line. */
  function noLineWords(key) {
    var d = diskOf(key);
    if (d && !d.readable) return 'This disk can’t be read, so nothing on it is evicted.';
    var holds = LISTED.some(function (k) { return ((stats.storage.kinds[k] || {}).disks || []).indexOf(key) >= 0; });
    return holds ? 'Nothing here is reclaimable: what is left is kept, being watched or arrived today.' : 'Nothing of your library is on this disk yet.';
  }

  /* With eviction off, or nothing evicted until something is set right, the order is only what would be. */
  function orderWords() {
    var none = idle() || (stats.foot || {}).state === 'downloads_off';
    return '\u00a0·\u00a0the longest untouched ' + (none ? 'would be' : 'is') + ' evicted first';
  }

  function reclHead() {
    var pane = panes.reclaimable;
    var small = pane.querySelector('.space-list-head small');
    if (!small) return;
    var c = small.querySelector('.space-count');
    if (!c) return;
    countTo(c, recl.summary.bytes);
    say(small.querySelector('[data-n]'), String(recl.summary.titles));
    small.lastChild.textContent = (recl.summary.titles === 1 ? ' title' : ' titles') + orderWords();
  }

  function drawReclaimable() {
    var pane = panes.reclaimable;
    var box = notices('reclaimable');
    pane.append(box);
    syncNotices(box, 'reclaimable');
    var head = el('div', 'space-list-head');
    var words = el('div');
    var t = el('h2', 'space-list-head__title', 'Reclaimable');
    t.tabIndex = -1;
    var small = el('small');
    if (recl.summary.titles) {
      var n = el('span', '', String(recl.summary.titles));
      n.setAttribute('data-n', '');
      var c = el('span', 'space-count', size(recl.summary.bytes));
      c.__bytes = recl.summary.bytes;
      add(small, c, text(' in '), n, el('span', '', (recl.summary.titles === 1 ? ' title' : ' titles') + orderWords()));
    } else {
      small.textContent = 'Nothing is reclaimable now';
    }
    pane.append(add(head, add(words, t, small)));
    recl.disks.forEach(function (d) {
      var sub = el('h3', 'space-sub', d.path);
      var dl = el('small', idle() ? 'is-idle' : '');
      dl.setAttribute('data-dline', d.key);
      var full = diskOf(d.key) || d;
      add(dl, diskWords(Object.assign({}, full, { reclaimable_bytes: full.reclaimable_bytes }), false));
      dl.__said = dl.textContent;
      sub.append(dl);
      pane.append(sub);
      if (!d.items.length) {
        pane.append(el('p', 'space-note', noLineWords(d.key)));
        return;
      }
      var list = el('ul', 'space-list');
      list.setAttribute('data-line', d.key);
      pane.append(list);
      var more = el('div', 'space-more-line');
      var a = el('a', 'space-more');
      a.href = '/?all=library&sort=next';
      add(a, el('span'), MM.dom.icon('i-chevron-right'));
      more.append(a);
      pane.append(more);
      syncLine(d, true);
    });
    if (recl.not_reclaimable.length) {
      var hs = el('h3', 'space-sub', 'Not reclaimable');
      hs.append(el('small', '', 'skipped: these could not be downloaded again as they are'));
      var list2 = el('ul', 'space-list');
      recl.not_reclaimable.forEach(function (it) { list2.append(hardRow(it)); });
      add(pane, hs, list2);
    }
  }

  /* What a row in the line says of when it was last touched. */
  function whenWords(it) {
    if (it.after_season !== null && it.after_season !== undefined) return 'Goes after season ' + it.after_season;
    if (it.last_watched_at) return 'Watched ' + ago(it.last_watched_at);
    return 'Never watched' + (it.added_at ? '\u00a0·\u00a0added ' + ago(it.added_at) : '');
  }

  function itemTitle(tag, name) {
    var node = el(tag, 'space-item__title');
    node.append(el('span', '', nbTitle(name)));
    return node;
  }

  function lineRow(it) {
    var li = el('li', 'space-item');
    li.setAttribute('data-id', it.media_item_id);
    var name = it.title;
    var words = el('div', 'space-item__text');
    var when = el('small', 'space-item__when');
    var w = el('span', '', whenWords(it));
    add(when, MM.dom.icon('i-clock-regular'), w);
    add(words, titleLink(itemTitle(it.ref ? 'a' : 'span', name), it.ref, it.show_title || name), when,
      el('small', '', (KIND_WORD[it.kind] || 'TV') + '\u00a0·\u00a0' + size(it.size_bytes)));
    var keep = el('button', 'watch-keep');
    keep.type = 'button';
    keep.setAttribute('data-space-keep', it.media_item_id);
    keep.setAttribute('aria-haspopup', 'menu');
    keep.setAttribute('aria-expanded', 'false');
    keep.setAttribute('aria-label', 'Keep ' + name);
    add(keep, el('span', '', 'Keep'), MM.dom.icon('i-chevron-down', 'watch-keep__chev'));
    if (keeping[it.media_item_id]) {
      keep.setAttribute('aria-disabled', 'true');
      keep.setAttribute('aria-busy', 'true');
    }
    return add(li, poster(it.poster_url, it), words, keep);
  }

  function hardRow(it) {
    var li = el('li', 'space-item');
    li.setAttribute('data-id', it.media_item_id);
    var words = el('div', 'space-item__text');
    var when = el('small', 'space-item__when');
    var w = el('span');
    add(w, el('span', 'space-tag space-tag--not', it.status === 'unchecked' ? WHY.unchecked : whyWords(it.reason)));
    if (it.copy_found_at || it.reason === 'none_found') w.append(text('\u00a0·\u00a0Checked ' + ago(it.copy_found_at || it.untouched_at || it.added_at)));
    add(when, MM.dom.icon('i-lock'), w);
    var name = it.title;
    add(words, titleLink(itemTitle(it.ref ? 'a' : 'span', name), it.ref, it.show_title || name), when,
      el('small', '', (KIND_WORD[it.kind] || 'TV') + '\u00a0·\u00a0' + size(it.size_bytes)));
    return add(li, poster(it.poster_url, it), words, el('span', 'space-quiet', 'Skipped'));
  }

  function makingOn(key) { return stats.notices.some(function (n) { return n.kind === 'making_room' && n.disk === key; }); }

  /* Bring one disk's line into line with the server: a row that went closes up where it stood, one
     that comes opens out where it belongs, each clipped to its own box so no words cross another's; the front is marked Next, or Evicting now while
     room is made there. *first*: drawn now, nothing moves. */
  function syncLine(d, first) {
    var list = panes.reclaimable.querySelector('[data-line="' + CSS.escape(d.key) + '"]');
    if (!list) return;
    var items = d.items.slice(0, SHOW);
    var have = {};
    var rows = toArray(list.children).filter(function (li) { return !li.inert; });
    rows.forEach(function (li) { have[li.getAttribute('data-id')] = li; });
    var want = {};
    items.forEach(function (it) { want[it.media_item_id] = true; });
    rows.forEach(function (li) { if (!want[li.getAttribute('data-id')]) collapse(li); });
    var at = null;
    var arrived = [];
    items.forEach(function (it) {
      var li = have[it.media_item_id];
      if (!li) {
        li = lineRow(it);
        arrived.push(li);
      }
      var next = at ? at.nextElementSibling : list.firstElementChild;
      while (next && next.inert) next = next.nextElementSibling;
      if (next !== li) list.insertBefore(li, next);
      at = li;
    });
    if (!first) arrived.forEach(growIn);
    var dk0 = diskOf(d.key);
    markFront(list, makingOn(d.key), first, idle() || !!dk0 && ['untrusted', 'stopped', 'downloads_off'].indexOf(dk0.held_by) >= 0);
    var more = list.nextElementSibling;
    if (more && more.classList.contains('space-more-line')) {
      var shown = {};
      items.forEach(function (it) { shown[it.show_title || it.title] = true; });
      var m = Math.max(0, d.titles - Object.keys(shown).length);
      more.hidden = !m;
      if (m) say(more.querySelector('.space-more > span'), 'and ' + m + ' more');
    }
    var dl = panes.reclaimable.querySelector('[data-dline="' + CSS.escape(d.key) + '"]');
    if (dl && !first) {
      var full = diskOf(d.key) || d;
      dl.classList.toggle('is-idle', idle());
      say(dl, diskWords(full, false));
    }
  }

  /* *stuck*: eviction cannot run on this disk, so nothing on it is next to go. */
  function markFront(list, evicting, first, stuck) {
    var rows = toArray(list.children).filter(function (li) { return !li.inert; });
    rows.forEach(function (li, i) {
      var w = li.querySelector('.space-item__when > span');
      var tag = w.querySelector('.space-next');
      var front = i === 0 && !stuck;
      li.classList.toggle('is-leaving', front && evicting);
      if (front && evicting) {
        if (tag) tag.remove();
        if (!li.__evicting) { li.__evicting = w.textContent; say(w, 'Evicting now'); }
        return;
      }
      if (front && !tag) {
        tag = el('i', 'space-next', 'Next');
        w.prepend(tag);
        if (!first) anim(tag, [{ opacity: 0, transform: 'scale(.85)' }, { opacity: 1, transform: 'none' }], dur());
      } else if (!front && tag) tag.remove();
    });
  }

  /* keep.js: the title *id* is kept. Off its line, until an Undo. */
  function kept(id, trigger) {
    if (!recl || !stats) return null;
    var found = null;
    recl.disks.forEach(function (d) {
      d.items.forEach(function (it, i) { if (it.media_item_id === id) found = { d: d, i: i, it: it }; });
    });
    if (!found) return null;
    var it = found.it;
    var d = found.d;
    var whole = !d.items.some(function (x) { return x !== it && (x.show_title || x.title) === (it.show_title || it.title); });
    var shift = function (by) {
      var s = stats.storage;
      var kind = s.kinds[it.kind];
      var dk = diskOf(d.key);
      var bytes = by * it.size_bytes;
      recl.summary.bytes += bytes;
      d.reclaimable_bytes += bytes;
      if (whole) { recl.summary.titles += by; d.titles += by; }
      if (dk) { dk.reclaimable_bytes += bytes; dk.evictable_bytes += bytes; }
      if (kind) { kind.reclaimable_bytes += bytes; if (whole) { kind.kept -= by; kind.reclaimable_titles += by; } }
      if (!dk || !dk.held_by) {
        s.reclaimable_bytes += bytes;
        s.evictable_bytes += bytes;
        if (!idle()) s.available_bytes += bytes;
        s.stays_bytes -= bytes;
      }
    };
    var here = isOpen && panes.reclaimable.contains(trigger);
    d.items.splice(found.i, 1);
    shift(-1);
    render();
    var focus = null;
    if (here) {
      var list = panes.reclaimable.querySelector('[data-line="' + CSS.escape(d.key) + '"]');
      var rows = list ? toArray(list.children).filter(function (li) { return !li.inert; }) : [];
      var next = rows[Math.min(found.i, rows.length - 1)];
      focus = next ? next.querySelector('.watch-keep') : panes.reclaimable.querySelector('.space-list-head__title');
    }
    return {
      focus: focus,
      undo: function () {
        // The figures may have come again since: the line to put it back on is today's.
        d = recl.disks.filter(function (x) { return x.key === d.key; })[0] || d;
        if (!d.items.some(function (x) { return x.media_item_id === id; })) {
          d.items.splice(found.i, 0, it);
          shift(1);
          render();
        }
        if (!isOpen || tab !== 'reclaimable') return null;
        return panes.reclaimable.querySelector('[data-space-keep="' + id + '"]');
      }
    };
  }

  /* The line's own Keep: an admin's keep of any title on disk, which Undo takes off again. */
  var keeping = {}; // the titles whose Keep or Undo is on its way, by id

  function busy(id, on) {
    if (on) keeping[id] = true; else delete keeping[id];
    toArray(panes.reclaimable.querySelectorAll('[data-space-keep="' + id + '"]')).forEach(function (b) {
      if (on) { b.setAttribute('aria-disabled', 'true'); b.setAttribute('aria-busy', 'true'); }
      else { b.removeAttribute('aria-disabled'); b.removeAttribute('aria-busy'); }
    });
    keepsInFlight += on ? 1 : -1;
    keepGen += 1;
    if (!on && keepsInFlight === 0) refreshQuietly();
  }

  function focusLost(trigger) {
    var active = document.activeElement;
    return !active || active === document.body || active === trigger || (menu && menu.contains(active)) || !document.body.contains(active);
  }

  function keepIt(trigger, days) {
    var id = trigger.getAttribute('data-space-keep');
    if (keeping[id]) return;
    var name = trigger.getAttribute('aria-label').replace(/^Keep /, '');
    var span = days === 'forever' ? 'forever' : 'for ' + days + ' days';
    busy(id, true);
    MM.api.postForm('/api/media/' + encodeURIComponent(id) + '/keep', { duration: days === 'forever' ? 'forever' : days + ' days', read_action: 'none' }).then(function (data) {
      var moveFocus = focusLost(trigger);
      var done = kept(id, trigger);
      var made = data && data.keep;
      if (moveFocus && done && done.focus) done.focus.focus({ preventScroll: true });
      core.toast('Kept ' + name + ' ' + span + '. It will not be evicted.', {
        variant: 'success',
        dialog: panel,
        action: done && made ? { label: 'Undo', onClick: function () { undoKeep(id, name, done, made); } } : null
      });
      busy(id, false);
    }, function (err) {
      core.toast(MM.api.messageOf(err, 'Couldn’t keep ' + name + '. Try again.'), { variant: 'error' });
      busy(id, false);
    });
  }

  /* Undo takes off only the keep made here, *made*: one somebody else has made since stays. */
  function undoKeep(id, name, done, made) {
    if (keeping[id]) return;
    var back = done.undo();
    if (back) back.focus({ preventScroll: true });
    busy(id, true);
    roomHeld += 1;
    var answer = function (message, variant) {
      core.toast(message, { variant: variant });
      roomHeld -= 1;
      toastRoom();
      busy(id, false);
    };
    MM.api.post('/api/media/' + encodeURIComponent(id) + '/unprotect', { read: made }).then(function () {
      answer('Keep undone for ' + name + '.', 'info');
    }, function (err) {
      kept(id, null);
      answer(MM.api.messageOf(err, 'Couldn’t undo for ' + name + '. It stays kept.'), 'error');
    });
  }

  watch.keep.joinPanel({
    kept: kept,
    started: function () { keepsInFlight += 1; keepGen += 1; },
    settled: function (saved) {
      keepsInFlight -= 1;
      keepGen += 1;
      if (keepsInFlight > 0) return;
      if (saved || refreshWaiting) refreshQuietly();
    }
  });

  /* ── Evicted: newest first, each group headed by when and what the room was for ── */

  var evictedShape = '';

  function groupKey(g) { return g.day + '|' + (g.for_title || '') + '|' + (g.keep_free_disk || ''); }

  function renderEvicted() {
    var pane = panes.evicted;
    if (!stats || !evicted) {
      if (!(failed.stats || failed.evicted) || evictedShape === 'failed') return;
      evictedShape = 'failed';
      redraw(pane, function () { pane.append(failure('Couldn’t load what was evicted.', tryAgain)); });
      return;
    }
    countNew();
    var shape = JSON.stringify([stats.mode, !!(evicted.groups.length || Object.keys(again).length)]);
    if (shape !== evictedShape) {
      evictedShape = shape;
      redraw(pane, drawEvicted, function () { return pane.querySelector('.space-list-head__title, .space-empty'); });
      return;
    }
    syncEvicted(false);
  }

  /* Evictions come since the tab was last looked at are counted on it. */
  function countNew() {
    var ids = {};
    evicted.groups.forEach(function (g) { g.items.forEach(function (it) { ids[it.id] = true; }); });
    if (knownEvicted) {
      var fresh = Object.keys(ids).filter(function (id) { return !knownEvicted[id]; }).length;
      if (fresh && !(isOpen && tab === 'evicted')) setCount(newCount + fresh);
    }
    knownEvicted = ids;
  }

  function evictedHead() {
    var rows = allRows();
    if (!rows.length) return 'Nothing in the last ' + evicted.days + ' days';
    var bytes = rows.reduce(function (n, it) { return n + (it.size_bytes || 0); }, 0);
    return plural(rows.length, 'title') + ' in the last ' + evicted.days + ' days\u00a0·\u00a0' + size(bytes);
  }

  /* The rows to show: the server's, and those on their way back it no longer lists. */
  function groupsShown() {
    // A title that is back is not evicted any more, whatever an answer asked for earlier says.
    var back = function (it) { var a = again[String(it.id)]; return a && a.gone; };
    var groups = evicted.groups.map(function (g) { return Object.assign({}, g, { items: g.items.filter(function (it) { return !back(it); }) }); });
    Object.keys(again).forEach(function (id) {
      var a = again[id];
      if (a.gone) return;
      var g = groups.filter(function (x) { return groupKey(x) === a.group; })[0];
      if (!g) {
        g = Object.assign({}, a.groupData, { items: [] });
        groups.push(g);
        groups.sort(function (x, y) { return Date.parse(y.at) - Date.parse(x.at); });
      }
      if (!g.items.some(function (it) { return String(it.id) === id; })) {
        g.items.push(a.item);
        g.items.sort(function (x, y) { return Date.parse(y.at) - Date.parse(x.at); });
      }
    });
    return groups.filter(function (g) { return g.items.length; });
  }

  function allRows() { return groupsShown().reduce(function (out, g) { return out.concat(g.items); }, []); }

  function drawEvicted() {
    var pane = panes.evicted;
    var head = el('div', 'space-list-head');
    var words = el('div');
    var t = el('h2', 'space-list-head__title', 'Evicted');
    t.tabIndex = -1;
    var small = el('small', '', evictedHead());
    small.__said = small.textContent;
    small.setAttribute('data-evicted-head', '');
    var more = el('a', 'space-more', 'Activity');
    more.href = '/history';
    more.append(MM.dom.icon('i-chevron-right'));
    pane.append(add(head, add(words, t, small), more));
    if (stats.mode === 'off' && !evicted.groups.length) {
      pane.append(empty('i-eject', 'Nothing has been evicted', 'Automatic eviction is off, so nothing is evicted to make room.'));
      return;
    }
    syncEvicted(true);
  }

  function groupWords(g) {
    var why = g.for_title ? 'for ' + g.for_title
      : g.keep_free_disk ? 'to keep ' + (g.keep_free_bytes ? size(g.keep_free_bytes) + ' free' : 'space free') + ' on ' + g.keep_free_disk : '';
    return why;
  }

  function groupHead(g) {
    var h = el('h3', 'space-group');
    h.setAttribute('data-group-head', groupKey(g));
    var s = el('span');
    add(s, el('b', '', whenOf(g.at)), text(groupWords(g) ? '\u00a0·\u00a0' + nbTitle(groupWords(g)) : ''));
    var sz = el('small', '', size(g.items.reduce(function (n, it) { return n + (it.size_bytes || 0); }, 0)));
    return add(h, s, sz);
  }

  function lastLine(it) {
    if (it.minutes_in) return 'Your place is kept: ' + plural(it.minutes_in, 'minute') + ' in';
    if (it.last_watched_at) return (it.kind === 'movie' ? 'Last watched ' : 'Show last watched ') + ago(it.last_watched_at);
    return '';
  }

  function evictedRow(it) {
    var li = el('li', 'space-item space-item--evicted');
    li.setAttribute('data-id', String(it.id));
    var name = it.title;
    var mini = poster(it.poster_url, it);
    var words = el('div', 'space-item__text');
    var when = el('small', 'space-item__when');
    when.append(el('span', '', (KIND_WORD[it.kind] || 'TV') + '\u00a0·\u00a0' + size(it.size_bytes)));
    add(words, itemTitle('span', name), when, lastLine(it) ? el('small', '', lastLine(it)) : null);
    add(li, mini, words);
    art(mini);
    if (!it.redownload) return li;
    var b = el('button', 'btn btn--sm btn--secondary space-redo space-go');
    b.type = 'button';
    b.setAttribute('aria-label', 'Re-download ' + name);
    var fill = el('i', 'space-go__fill');
    fill.setAttribute('aria-hidden', 'true');
    var sayIt = el('span', 'space-go__say');
    add(sayIt, MM.dom.icon('i-download'), el('span', '', 'Re-download'));
    sayIt.__said = sayIt.textContent;
    add(b, fill, sayIt);
    li.append(b);
    var a = again[String(it.id)];
    if (a) paintGo(li, a, true);
    return li;
  }

  /* A picture drained of colour, with a copy over it that rises as --got goes to 1. */
  function art(box) {
    box.classList.add('space-art');
    var img = box.querySelector('img');
    if (img && !box.querySelector('.space-art__fill')) {
      var top = img.cloneNode(false);
      top.classList.add('space-art__fill');
      top.setAttribute('aria-hidden', 'true');
      img.after(top);
    }
    box.style.setProperty('--got', 0);
  }

  /* Bring the groups and their rows into line: a new eviction rises in at the head of its group, a
     group that is new comes with it, one whose last row went closes up. */
  function syncEvicted(first) {
    var pane = panes.evicted;
    var groups = groupsShown();
    say(pane.querySelector('[data-evicted-head]'), evictedHead());
    var heads = {};
    toArray(pane.querySelectorAll('.space-group')).forEach(function (h) { if (!h.inert) heads[h.getAttribute('data-group-head')] = h; });
    var wanted = {};
    var prevList = pane.querySelector('.space-list-head');
    var play = core.flip(toArray(pane.querySelectorAll('.space-item:not(.is-gone), .space-group')));
    var moved = false;
    groups.forEach(function (g) {
      var key = groupKey(g);
      wanted[key] = true;
      var h = heads[key];
      var list;
      if (!h) {
        h = groupHead(g);
        list = el('ul', 'space-list');
        list.setAttribute('data-group', key);
        if (!first) h.classList.add('is-new');
        prevList.after(h);
        h.after(list);
        moved = true;
      } else {
        list = h.nextElementSibling;
        h.querySelector('small').textContent = size(g.items.reduce(function (n, it) { return n + (it.size_bytes || 0); }, 0));
        h.querySelector('b').textContent = whenOf(g.at);
      }
      var have = {};
      toArray(list.children).forEach(function (li) { if (!li.inert) have[li.getAttribute('data-id')] = li; });
      var want = {};
      g.items.forEach(function (it) { want[String(it.id)] = true; });
      Object.keys(have).forEach(function (id) { if (!want[id]) collapse(have[id]); });
      var at = null;
      g.items.forEach(function (it) {
        var id = String(it.id);
        var li = have[id];
        if (!li) {
          li = evictedRow(it);
          if (!first) { li.classList.add('is-new'); moved = true; }
        }
        var next = at ? at.nextElementSibling : list.firstElementChild;
        while (next && next.inert) next = next.nextElementSibling;
        if (next !== li) list.insertBefore(li, next);
        at = li;
      });
      prevList = list;
    });
    Object.keys(heads).forEach(function (key) {
      if (wanted[key]) return;
      var list = heads[key].nextElementSibling;
      collapse(heads[key]);
      if (list) collapse(list);
    });
    if (moved && !first) play();
  }

  /* ── Re-download: Evicted → Queued → Downloading N% → Ready → Play ── */

  // The steps at which nothing comes in yet, each with its icon; drawn as Queued is.
  var HELD = { queued: 'i-clock', searching: 'i-magnifying-glass', waiting_for_space: 'i-clock', needs_attention: 'i-triangle-exclamation' };

  function rowOf(id) { return panes.evicted.querySelector('.space-item[data-id="' + id + '"]'); }

  function paintGo(li, a, now) {
    var b = li && li.querySelector('.space-go');
    if (!b) return;
    b.classList.remove('is-queued', 'is-downloading', 'is-ready', 'is-play');
    // Almost ready: the file is in and the library does not list it yet; it looks as a download that is whole.
    b.classList.add('is-' + (a.step === 'arriving' ? 'downloading' : HELD[a.step] ? 'queued' : a.step));
    b.setAttribute('aria-disabled', a.step === 'play' ? 'false' : 'true');
    var name = a.item.title;
    var words = a.step === 'queued' ? 'Queued' : HELD[a.step] ? MM.downloading.label[a.step] : a.step === 'downloading' ? 'Downloading ' + a.pct + '%'
      : a.step === 'arriving' ? 'Almost ready' : a.step === 'ready' ? 'Ready' : 'Play';
    b.setAttribute('aria-label', a.step === 'play' ? 'Play ' + name : name + ': ' + words);
    if (a.step === 'downloading') b.style.setProperty('--got', a.pct / 100);
    else if (a.step === 'arriving') b.style.setProperty('--got', 1);
    else b.style.removeProperty('--got');
    var s = b.querySelector('.space-go__say');
    var node = el('span', 'space-go__say-in');
    var name2 = HELD[a.step] || { arriving: 'i-clock', ready: 'i-check', play: 'i-play' }[a.step];
    if (name2) node.append(MM.dom.icon(name2));
    if (a.step === 'downloading') {
      add(node, text('Downloading '), el('span', 'space-go__pct', a.pct + '%'));
    } else node.append(text(words));
    var pct = s.querySelector('.space-go__pct');
    if (a.step === 'downloading' && pct && s.__said && s.__said.indexOf('Downloading') === 0) {
      pct.textContent = a.pct + '%';
      s.__said = 'Downloading ' + a.pct + '%';
    } else if (now) {
      s.textContent = '';
      toArray(node.childNodes).forEach(function (c) { s.append(c); });
      s.__said = words;
    } else {
      sayGo(s, node, words);
    }
    var mini = li.querySelector('.space-art');
    if (mini) {
      var got = a.step === 'downloading' ? a.pct / 100 : a.step === 'ready' || a.step === 'play' ? 1 : 0;
      mini.classList.toggle('is-settling', a.step === 'ready');
      mini.classList.toggle('is-back', got >= 1);
      mini.style.setProperty('--got', got);
    }
  }

  /* The button's words cross-fade, keeping the button's own size. */
  function sayGo(s, node, words) {
    if (s.__said === words) return;
    s.__said = words;
    var inner = el('span', 'space-go__say');
    toArray(node.childNodes).forEach(function (c) { inner.append(c); });
    var old = toArray(s.childNodes);
    if (reduce() || !s.animate) {
      s.textContent = '';
      toArray(inner.childNodes).forEach(function (c) { s.append(c); });
      return;
    }
    var ghost = el('span', 'space-go__say space-ghost');
    ghost.setAttribute('aria-hidden', 'true');
    old.forEach(function (c) { if (c.classList && c.classList.contains('space-ghost')) c.remove(); else ghost.append(c); });
    s.textContent = '';
    toArray(inner.childNodes).forEach(function (c) { s.append(c); });
    var b = s.parentNode;
    Object.assign(ghost.style, { left: '0', right: '0', top: '0', bottom: '0' });
    b.append(ghost);
    anim(s, [{ opacity: 0, transform: 'translateY(3px)' }, { opacity: 1, transform: 'none' }], dur(), { delay: dur() * 0.3, fill: 'backwards' });
    after(anim(ghost, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-3px)' }], dur() * 0.8, { fill: 'forwards' }), function () { ghost.remove(); });
  }

  function findGroup(id) {
    var out = null;
    evicted.groups.forEach(function (g) { g.items.forEach(function (it) { if (String(it.id) === id) out = { g: g, it: it }; }); });
    return out;
  }

  function goAgain(b) {
    var li = b.closest('.space-item');
    var id = li.getAttribute('data-id');
    var a = again[id];
    if (a && a.step === 'play') { play(a); return; }
    if (a) return;
    var found = findGroup(id);
    if (!found || !found.it.redownload) return;
    var groupData = Object.assign({}, found.g, { items: [] });
    a = again[id] = { item: found.it, group: groupKey(found.g), groupData: groupData, step: 'queued', pct: 0, since: Date.now() };
    var name = found.it.title;
    paintGo(li, a);
    function unqueue() {
      delete again[id];
      var row = rowOf(id);
      if (row) row.replaceWith(evictedRow(found.it));
    }
    MM.api.post('/api/media/redownload', found.it.redownload).then(function (r) {
      if (r && r.setup) { unqueue(); core.toast(r.setup, { variant: 'info', duration: 10000 }); return; }
      core.toastQueuedAgainAsking(name);
      a.asked = true;
      schedule();
    }, function (err) {
      unqueue();
      core.toast(MM.api.messageOf(err, 'Couldn’t ask for ' + name + ' again. Try again.'), { variant: 'error', duration: err.data && err.data.setup ? 10000 : 0 });
    });
  }

  panes.evicted.addEventListener('click', function (e) {
    var b = e.target.closest('.space-go');
    if (b) goAgain(b);
  });

  /* Asks the server after each title on its way back, all in one: a film by its TMDB id, a
     season by its show's TVDB id. */
  function againUrl(ids) {
    var movie = [], tvdb = [];
    ids.forEach(function (id) {
      var r = again[id].item.redownload;
      if (r.tvdb_id) { if (tvdb.indexOf(r.tvdb_id) < 0) tvdb.push(r.tvdb_id); }
      else if (r.tmdb_id && movie.indexOf(r.tmdb_id) < 0) movie.push(r.tmdb_id);
    });
    var q = [];
    if (movie.length) q.push('movie=' + movie.join(','));
    if (tvdb.length) q.push('tvdb=' + tvdb.join(','));
    return '/api/watch/again?' + q.join('&');
  }

  /* The server names the titles still evicted, each with its step: one it no longer names is
     back, and one an admin has deleted since is gone. A download gone is not, as it may have gone without being imported. The downloads say
     how far one has come. */
  function followDownloads() {
    var ids = Object.keys(again).filter(function (id) { return again[id].asked && !again[id].done; });
    if (!ids.length) return;
    var downloads = MM.api.get('/api/downloads').then(function (data) { return data.items || []; }, function () { return []; });
    Promise.all([MM.api.get(againUrl(ids)), downloads]).then(function (got) {
      ids.forEach(function (id) {
        var a = again[id];
        var r = a.item.redownload;
        var left = (got[0].titles || []).filter(function (t) {
          return r.tvdb_id ? t.tvdb_id === r.tvdb_id && t.season === r.season_number : t.season === null && t.tmdb_id === r.tmdb_id;
        })[0];
        if (!left || left.step === 'ready') { step(id, 'ready'); return; }
        // Deleted by an admin since, it is not coming back nor evicted: its row leaves, unannounced.
        if (left.step === 'gone') { a.done = true; backOnDisk(id); return; }
        var d = got[1].filter(function (x) {
          if (!r.tmdb_id) return x.kind === 'show' && x.title === showOf(r.title);
          return x.key === (r.season_number == null ? 'movie-' : 'tv-') + r.tmdb_id;
        })[0];
        if (d) a.ref = 'tmdb-' + d.key;
        if (d && d.state === 'downloading' && d.percent >= 1) step(id, 'downloading', Math.min(100, Math.round(d.percent)));
        else if (left.step === 'downloading') step(id, 'downloading', Math.min(100, left.pct || 1));
        else if (left.step === 'arriving') step(id, 'arriving');
        else if (HELD[left.step]) step(id, left.step);
      });
    }, function () {});
  }

  function step(id, to, pct) {
    var a = again[id];
    if (!a || a.done || (to === a.step && pct === a.pct)) return;
    a.step = to;
    a.pct = pct || 0;
    paintGo(rowOf(id), a);
    if (to !== 'ready') return;
    a.done = true;
    var name = a.item.title;
    core.toast(name + ' is ready to watch.', { variant: 'success' });
    live.textContent = name + ' is ready to watch.';
    setTimeout(function () {
      a.step = 'play';
      paintGo(rowOf(id), a);
      // It is back, so no longer evicted: after a beat on Play its row leaves, and its group with it.
      setTimeout(function () { backOnDisk(id); }, LEAVE_MS);
    }, PLAY_MS);
  }

  function backOnDisk(id) {
    var a = again[id];
    if (!a || a.gone) return;
    a.gone = true;
    var li = rowOf(id);
    if (li && li.contains(document.activeElement)) panes.evicted.querySelector('.space-list-head__title').focus({ preventScroll: true });
    if (evicted) evicted.groups.forEach(function (g) { g.items = g.items.filter(function (it) { return String(it.id) !== id; }); });
    if (isOpen) syncEvicted(false);
  }

  function play(a) {
    var r = a.item.redownload;
    var ref = a.ref || (r.tmdb_id ? 'tmdb-movie-' + r.tmdb_id : '');
    var link = el('a');
    if (ref) titleLink(link, ref, a.item.title);
    else link.href = '/?q=' + encodeURIComponent(showOf(r.title));
    link.hidden = true;
    root.append(link);
    link.click();
    link.remove();
  }

  /* ── The rest of the page ── */

  /* The one Keep menu: out of the page, which the panel puts out of reach, and
     with the choice only an admin has. */
  var menu = byId('watch-keep-menu');
  if (menu) {
    var forever = el('button', 'watch-keep-menu__item', 'Keep forever');
    forever.type = 'button';
    forever.setAttribute('role', 'menuitem');
    forever.tabIndex = -1;
    forever.setAttribute('data-days', 'forever');
    menu.append(forever);
    document.body.append(menu);
  }
  var spaceMenu = menu ? watch.keep.menu(menu, {
    trigger: '[data-space-keep]',
    canOpen: function (t) { return !keeping[t.getAttribute('data-space-keep')]; },
    choose: function (t, item) { keepIt(t, item.getAttribute('data-days')); },
    spare: function () { return panes.reclaimable.querySelector('.space-list-head__title'); }
  }) : null;

  function closeMenus() {
    watch.keep.closeMenu(false);
    if (spaceMenu) spaceMenu.close(false);
  }

  /* A keep or a delete in the list or a title's details changes the figures: those that end
     together, as a show's seasons do, ask for them once. */
  var doneTimer = 0;
  document.addEventListener('mm:watch-admin', function (e) {
    if (!e.detail || e.detail.phase !== 'done') return;
    clearTimeout(doneTimer);
    doneTimer = setTimeout(MM.api.poll(refreshQuietly), DONE_MS);
  });

  // A panel opened by the address before the page loaded has asked already.
  function firstLoad() { if (!refreshSeq) refreshQuietly(); }
  if (document.readyState === 'complete') firstLoad();
  else window.addEventListener('load', firstLoad);
})();
