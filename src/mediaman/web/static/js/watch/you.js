/* Watch: the pane over Watch that holds settings, disk space, downloads, activity and profile
 * (templates/_you.html), on MM.you. A *place* is a path such as storage/evicted; a *pane* is the
 * fragment at /pane/<name> that draws it, one view for each of its places.
 *
 *   MM.you.shown(name)           whether the pane is open on a place of that pane, or one whose
 *                                path starts with *name*
 *   MM.you.scroller(view)        the element that scrolls that view, in place of the window
 *   MM.you.go(path, {replace, from, opener})
 *                                opens the pane at a place, or steps to it, as one entry of the
 *                                history; the place on show is scrolled to its top. *from* names
 *                                the title whose page it leaves, which the pane's Back leads to
 *   MM.you.close()               a Promise of whether the pane goes (false: kept for unsaved changes)
 *   MM.you.up(within)            Back; *within* goes to the place above, never back to a title
 *   MM.you.retitle()             the bar again, once a view knows its name
 *   MM.you.guard(name, {dirty(from, to), discard(to), title, body})
 *                                asked before every way out of a view of the pane; *to* is the
 *                                path it goes to, null when the pane closes or the page is left.
 *                                *title* and *body* are words, or give them for *to*
 *   MM.you.remember(pane, {read, put})
 *                                read() is kept with the entry as its view is left, and put(value)
 *                                is called after mm:you-shown when the person comes back
 *   MM.you.frame(place, {title(path)})
 *                                gives the names of *place* and the places below it
 *   MM.you.insert(html)          puts a pane's fragment in and gives back its root
 *   MM.you.reread()              mm:you-shown once more, with again in its detail, for the view on
 *                                show to read anew
 *   mm:you-shown, mm:you-hidden  on document, with detail {group, view, path, back}: the pane's
 *                                name, the place twice, and whether it was reached by going back
 *   MMTaste.openCheckin({from})
 *                                opens What you like, the check-in over Watch, loading it first:
 *                                profile/taste, as a path, a link or a row of the pane, opens it too
 *   MM.history.address           {read(), write(params, 'push'|'replace')}: Activity's filters, in h
 *
 * The address is /?you=<path>[&h=<Activity's filters>]: the layer 'you' of watch/address.js. Where
 * Google's Cast script has been on the page (watch/cast-sender.js), the pane does not open on it:
 * the page is loaded again at the pane's address.
 *
 * Each pane's fragment is fetched once per page life, then its styles, then its scripts in order.
 * Profile's is fetched ahead once the pointer nears the profile button, or it is pressed or focused,
 * and only put in the pane when it is opened.
 *
 * Each step inside the pane is one entry of the history, which holds the place it came from
 * (mmWas), so that Back goes there, or else to the place above.
 *
 * The check-in opens by itself once, when Watch's page data says mediaman does not know the person
 * yet (taste_invite.auto_open), the page has settled and nothing else is open over it; a portrait a
 * scan rewrote since they last looked puts a dot on the profile button until they do.
 *
 * Needs watch/core.js, watch/address.js, modal-a11y.js, core/dom.js and ui-feedback.js. Uses:
 * watch/cast-sender.js, where the page has it.
 */
(function () {
  'use strict';

  var root = document.getElementById('you');
  var address = window.MMWatch && window.MMWatch.address;
  if (!root || !address) return;

  /* Every place: its path, its name, the pane that draws it and whether a viewer may open it. */
  var LIBRARIES_VIEW = /^settings\/libraries\/((not-taken\/)?(library-[\w-]{1,64}|title-(movie|tv)-\d{1,18})|choose|paths|not-taken)$/;
  var PLACES = [
    ['settings', 'Settings', 'tiles', true],
    ['storage', 'Disk space', 'disk'],
    ['storage/reclaimable', 'Next to go', 'disk'],
    ['storage/evicted', 'Evicted', 'disk'],
    ['storage/films', 'Films', 'disk'],
    ['storage/tv', 'TV', 'disk'],
    ['storage/anime', 'Anime', 'disk'],
    ['storage/other', 'Other', 'disk'],
    ['storage/add', 'Add a disk', 'disk'],
    [/^storage\/add\/(what|ready)$/, 'Add a disk', 'disk'],
    [/^storage\/disk\/\d{1,18}$/, 'Disk', 'disk'],
    ['downloads', 'Downloads', 'downloads', true],
    [/^downloads\/copies\/(movie|tv)-[1-9]\d{0,9}(:better)?$/, 'Other copies', 'downloads'],
    [/^downloads\/indexer-\d{1,18}$/, 'Indexer', 'downloads'],
    ['downloads/indexer-new', 'Add an indexer', 'downloads'],
    ['downloads/order', 'Who goes first', 'downloads'],
    ['downloads/nzbget', 'NZBGet', 'downloads'],
    ['downloads/library-movie', 'Films', 'downloads'],
    ['downloads/library-tv', 'TV', 'downloads'],
    ['downloads/library-anime', 'Anime', 'downloads'],
    ['settings/libraries', 'Libraries', 'libraries'],
    ['settings/libraries/choose', 'Choose a title', 'libraries'],
    ['settings/libraries/paths', 'Finished downloads', 'libraries'],
    [/^settings\/libraries\/not-taken$/, 'Copies not taken', 'libraries'],
    [LIBRARIES_VIEW, 'Libraries', 'libraries'],
    ['settings/users', 'People', 'people'],
    [/^settings\/users\/\d{1,18}$/, 'People', 'people'],
    ['history', 'Activity', 'activity', true],
    ['settings/ai', 'AI', 'ai'],
    ['settings/email', 'Email', 'email'],
    ['settings/email/letter', 'The next email', 'email'],
    ['tvs', 'TVs', 'tvs', true],
    ['tvs/pair', 'Pair a TV', 'tvs', true],
    ['settings/connections', 'Connections', 'connections'],
    ['settings/connections/plex', 'Plex', 'connections'],
    ['settings/connections/tmdb', 'TMDB', 'connections'],
    ['settings/connections/omdb', 'OMDb', 'connections'],
    ['profile', 'Profile', 'profile', true],
    ['profile/picture', 'Picture', 'profile', true],
    ['profile/password', 'Password', 'profile', true],
    ['profile/plex', 'Plex account', 'profile', true],
    ['profile/devices', 'Devices & TVs', 'profile', true],
    ['profile/notifications', 'Your emails', 'profile', true],
    ['profile/audio', 'Audio language', 'profile', true],
    ['profile/subtitles', 'Subtitles', 'profile', true],
    ['profile/subtitles/language', 'Subtitle language', 'profile', true],
    ['profile/taste', 'What you like', 'profile', true],
    ['profile/security', 'Security', 'profile', true],
    ['profile/security/two-step', 'Authenticator app', 'profile', true],
    ['profile/security/codes', 'Recovery codes', 'profile', true],
    ['profile/claude', 'Connect Claude', 'profile', true],
    ['settings/setup', 'Finish setting up', 'setup'],
    [/^settings\/setup\/(plex|tmdb|library|nzbget|indexer|email|address|delete)$/, 'Finish setting up', 'setup']
  ].map(function (p) { return { at: p[0], title: p[1], pane: p[2], viewer: !!p[3] }; });
  // Old places, each to where its page is now, applied in order.
  var MOVED = [
    [/^settings\/(general|integrations(\/docker)?)$/, 'settings/connections'],
    [/^settings\/integrations\/(plex|tmdb|omdb)$/, 'settings/connections/$1'],
    [/^settings\/(integrations\/email|newsletter)$/, 'settings/email'],
    [/^settings\/integrations\/(ai|openai|anthropic)$/, 'settings/ai'],
    [/^profile\/email$/, 'profile/notifications'],
    [/^settings\/(files|profiles|media)$/, 'settings/libraries'],
    [/^settings\/files\//, 'settings/libraries/'],
    [/^(settings\/libraries)\/(doubts|turned|new|rules-\d+)(\/.*)?$/, '$1'],
    [/^settings\/(indexers|clients|engine|downloading)(?=\/|$)/, 'downloads'],
    [/^settings\/cleanup$/, 'storage'],
    [/^settings\/tvs$/, 'tvs'],
    [/^settings\/overview\/(?=.)/, 'settings/setup/'],
    [/^settings\/overview$/, 'settings']
  ];
  var H_KEYS = ['q', 'user', 'action', 'title', 'since', 'until', 'date', 'page', 'event']; // Activity's own
  var HOME = 'settings'; // the tiles: the place with no Back
  var FAILED = 'That did not load. Try again.';
  var HIDE_MS = 260; // the panel's slide (--dur-slow) and a frame
  var FADE_MS = 150; // a view's fade over the wait for it, or into the one before (--dur-fast)
  var WAIT_MS = 150; // a pane not yet in that comes within this is stepped to as one that was
  var DRAW_MS = 300;
  var IDLE_MS = 1500; // where the browser cannot say when it is idle
  var TASTE = 'profile/taste'; // What you like: the check-in, not a view of the pane
  var SETTLE_MS = 1800; // the page has drawn its rows before the check-in comes by itself
  var HANDS_OFF_MS = 2000; // and the person has not typed, pointed or scrolled for this long
  var RECHECK_MS = 500; // how often a check-in kept waiting looks again

  var admin = root.hasAttribute('data-admin');
  var panel = root.querySelector('.you__panel');
  var views = root.querySelector('.you__views');
  var backBtn = root.querySelector('[data-you-back]');
  var backLabel = root.querySelector('.you__back-label');
  var title = root.querySelector('.you__title');
  var veil = root.querySelector('.you__veil');
  var profileBtn = document.querySelector('.profile-btn');
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  var phone = window.matchMedia('(max-width: 699.98px)');

  var openNow = false;
  var path = null; // what is on show
  var opener = null; // what had the focus before the pane opened
  var letPageGo = null;
  var hideTimer = null;
  var loads = {}; // each pane's fragment and assets, by pane: a Promise of whether it is in
  var ready = {}; // the panes that are in
  var ahead = {}; // each pane's fragment fetched ahead, by pane: {h, got: Promise of its text}
  var fetched = {}; // each style and script asked for, by its address
  var inserted = {}; // each pane's markup once in the page, ready or not
  var guards = {};
  var frames = {};
  var remembers = {};
  var kept = {}; // what a view wanted back, by the id of the entry it was left on
  var shownId = null; // the entry the view on show belongs to
  var shownAt = 0; // and how far along the history it stands
  var moving = null; // the view transition under way
  var asking = null; // the question on show
  var turn = 0; // counts each show, so a pane that comes in is placed for the latest only
  var pressedIn = false; // the press that ends in a click began in the panel

  /* ── Places and addresses ── */

  function rowOf(p) {
    for (var i = 0; i < PLACES.length; i++) {
      var at = PLACES[i].at;
      if (typeof at === 'string' ? at === p : at.test(p)) return PLACES[i];
    }
    return null;
  }

  function paneOf(p) { return (rowOf(p) || {}).pane; }

  /* Whether *p* is of *name*: its pane, or the first part of its path. */
  function ofName(p, name) { return !!p && (paneOf(p) === name || p.split('/')[0] === name); }

  function keyed(map, p) { return map[paneOf(p)] || map[p.split('/')[0]]; }

  function clean(p) {
    p = MOVED.reduce(function (to, m) { return to.replace(m[0], m[1]); }, String(p || '').replace(/^\/+|\/+$/g, ''));
    return rowOf(p) ? p : 'profile';
  }

  function allowed(p) { return admin || rowOf(p).viewer; }

  /* The place above *p*; the tiles have none. */
  function parentOf(p) {
    if (p === HOME) return null;
    var up = p.split('/').slice(0, -1).join('/');
    if (up === 'downloads/copies') return 'downloads';
    if (up === 'storage/disk') return 'storage';
    if (!up || up === 'settings/connections' || up === 'settings/setup') return HOME;
    return up;
  }

  /* The place an old link's hash named. */
  function fromHash(p, hash) {
    var m;
    if (p.split('/')[0] === 'settings' && (m = /^setg-([a-z]+)$/.exec(hash))) return 'settings/' + m[1];
    if (p.split('/')[0] === 'settings' && (m = /^intg-([a-z]+)$/.exec(hash))) return 'settings/integrations/' + m[1];
    if (p.split('/')[0] === 'profile' && hash === 'plex') return 'profile/plex';
    return null;
  }

  function hOf(params) {
    var out = new URLSearchParams();
    var get = typeof params.get === 'function' ? function (k) { return params.get(k); } : function (k) { return params[k]; };
    H_KEYS.forEach(function (k) {
      var v = get(k);
      if (v !== null && v !== undefined && v !== '') out.set(k, String(v));
    });
    return out.toString();
  }

  /* The page's own address with the pane at *p*; no hash, so what a hash opens closes under it. */
  function addressOf(p, h) {
    var base = address.url({ you: null, h: null }, '');
    return base + (base.indexOf('?') === -1 ? '?' : '&') + 'you=' + p + (h ? '&h=' + encodeURIComponent(h) : '');
  }

  /* The pane's place a link leads to: an old page of it, or the pane's own address. */
  function placeOf(href) {
    var to;
    try { to = new URL(href, window.location.href); } catch (e) { return null; }
    if (to.origin !== new URL(window.location.href).origin) return null;
    to = new URL(address.plain(to.pathname + to.search + to.hash), to.origin);
    if (to.pathname !== '/' || !to.searchParams.has('you')) return null;
    var p = clean(to.searchParams.get('you'));
    return { path: clean(fromHash(p, to.hash.replace(/^#/, '')) || p), h: to.searchParams.get('h') || '' };
  }

  /* The address the page was loaded at, put as the pane has it: an old hash becomes its place,
     an old page of the app (a bookmark, a reload) becomes the pane over Watch as a click on it
     does, and a viewer sent to a place of an admin's is left on Watch. */
  (function settle() {
    var query = new URLSearchParams(window.location.search);
    var p, h, mapped, base = window.location.pathname;
    if (query.has('you')) {
      p = clean(query.get('you'));
      mapped = fromHash(p, window.location.hash.replace(/^#/, ''));
      if (mapped) p = clean(mapped);
      h = query.get('h');
      query.delete('you');
      query.delete('h');
    } else {
      var place = placeOf(window.location.href);
      if (!place) return;
      p = place.path;
      h = place.h;
      mapped = true;
      base = '/';
      query = new URLSearchParams();
    }
    var rest = query.toString();
    var to = base + (rest ? '?' + rest : '');
    if (allowed(p)) to += (rest ? '&' : '?') + 'you=' + p + (h ? '&h=' + encodeURIComponent(h) : '');
    if (!mapped) to += window.location.hash;
    window.history.replaceState(window.history.state, '', to);
  })();

  /* ── The entries ── */

  function entry() { return window.history.state || {}; }
  function entryId() { return entry().mm ? entry().mm.id : null; }
  function entryAt() { return entry().mm ? entry().mm.at : 0; }

  function note(extra) {
    window.history.replaceState(Object.assign({}, window.history.state, extra), '', window.location.href);
  }

  /* The title whose page this entry was opened from, by name: kept with the entry, so a reload knows it. */
  function overTitle() { return entry().mmFrom || null; }

  function pushTo(p, was, from, h) {
    var before = entry();
    address.push('you', addressOf(p, h));
    // A step to the same place with other filters comes from where that one did, one entry further.
    if (was === p) note({ mmWas: before.mmWas, mmName: before.mmName, mmSteps: (before.mmSteps || 1) + 1, mmFrom: before.mmFrom });
    else note({ mmWas: was, mmName: was ? titleOf(was) : null, mmFrom: from || undefined });
    // Every place under this entry, lowest first, for a step past some of them.
    note({ mmUnder: was ? (before.mmUnder || []).concat(was) : [] });
  }

  /* The entry takes another place: what its view wanted back was the old one's. */
  function replaceWith(p, h) {
    delete kept[entryId()];
    address.replace('you', addressOf(p, h));
    note({ mmKept: undefined });
  }

  /* Keeps what the view on show wants back, with its entry while the page still stands there. */
  function keep() {
    var r = path && keyed(remembers, path);
    if (!r || !shownId) return;
    var value = r.read();
    kept[shownId] = value;
    if (entryId() === shownId) note({ mmKept: value });
  }

  /* ── The guard ── */

  /* True when nothing is lost; else a Promise of whether the person let it go. */
  function ask(to) {
    var g = openNow && path ? keyed(guards, path) : null;
    if (!g || !g.dirty(path, to)) return true;
    if (asking) return asking;
    function words(said) { return typeof said === 'function' ? said(to) : said; }
    asking = window.UIFeedback.confirm({
      title: words(g.title) || 'Discard unsaved changes?',
      body: words(g.body) || '',
      confirmLabel: 'Discard',
      confirmVariant: 'danger',
      cancelLabel: 'Keep editing'
    }).then(function (yes) {
      asking = null;
      if (yes) g.discard(to);
      return yes;
    });
    return asking;
  }

  function then(answer, fn) {
    if (answer === true) fn();
    else answer.then(function (yes) { if (yes) fn(); });
  }

  /* ── Loading ── */

  function words(text) { return String(text || '').split(/\s+/).filter(Boolean); }

  function had(sel, attr, url) {
    return Array.prototype.some.call(document.querySelectorAll(sel), function (n) { return n.getAttribute(attr) === url; });
  }

  /* Only the app's own files: a path under /static/, never another host's. */
  function ours(url) { return /^\/static\/[^\\]*$/.test(url) && url.indexOf('//') === -1; }

  function style(href) {
    if (!ours(href)) return Promise.resolve();
    if (!fetched[href]) {
      fetched[href] = had('link[rel="stylesheet"]', 'href', href) ? Promise.resolve() : new Promise(function (resolve) {
        var link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = href;
        // A style that fails leaves the pane plainer, not shut.
        link.onload = link.onerror = function () { resolve(); };
        document.head.appendChild(link);
      });
    }
    return fetched[href];
  }

  /* Fetched now, all at once, though each runs only once the one before it has: one that fails
     stops those after it, so asking again runs them in their order. */
  function preload(src) {
    if (!ours(src) || fetched[src] || had('script', 'src', src) || had('link[rel="preload"]', 'href', src)) return;
    var link = document.createElement('link');
    link.rel = 'preload';
    link.as = 'script';
    link.href = src;
    document.head.appendChild(link);
  }

  /* What does not come is asked for once more: one dropped answer is no reason to stop. A refusal
     is an answer. */
  function twice(ask) {
    return ask().catch(function (err) {
      if (err && err.refused) throw err;
      return ask();
    });
  }

  function add(src) {
    return new Promise(function (resolve, reject) {
      var el = document.createElement('script');
      el.src = src;
      el.async = false;
      el.onload = function () { resolve(); };
      el.onerror = function () {
        el.remove();
        // What was fetched ahead and did not come is not to be taken as the answer again.
        Array.prototype.forEach.call(document.querySelectorAll('link[rel="preload"]'), function (link) {
          if (link.getAttribute('href') === src) link.remove();
        });
        reject(new Error(src));
      };
      document.head.appendChild(el);
    });
  }

  function script(src) {
    if (!ours(src)) return Promise.reject(new Error(src));
    if (!fetched[src]) {
      fetched[src] = had('script', 'src', src) ? Promise.resolve()
        : twice(function () { return add(src); }).catch(function (err) { delete fetched[src]; throw err; });
    }
    return fetched[src];
  }

  function insert(html) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var got = doc.querySelector('[data-you-group]');
    if (!got) throw new Error('no fragment');
    var node = document.importNode(got, true);
    Array.prototype.forEach.call(node.querySelectorAll('.you-view'), function (v) { v.inert = true; });
    views.appendChild(node);
    return node;
  }

  function hNow(g) {
    return g === 'activity' ? hOf(new URLSearchParams(new URLSearchParams(address.location().search).get('h') || '')) : '';
  }
  function request(g, h) { return window.fetch('/pane/' + g + (h ? '?' + h : ''), { credentials: 'same-origin' }); }

  /* The browser fetches a fragment's styles and scripts too, at its leisure, to have them at hand. */
  function warm(html) {
    ['styles', 'scripts'].forEach(function (kind) {
      var m = new RegExp('data-' + kind + '="([^"]*)"').exec(html);
      words(m && m[1]).forEach(function (url) {
        if (!ours(url) || fetched[url] || had('link[rel="prefetch"]', 'href', url)) return;
        var link = document.createElement('link');
        link.rel = 'prefetch';
        link.href = url;
        document.head.appendChild(link);
      });
    });
  }

  /* A pane's fragment fetched before it is opened: what fails is let go quietly, to be asked for again. */
  function prefetch(g) {
    if (ready[g] || loads[g] || ahead[g]) return;
    var got = request(g, hNow(g)).then(function (res) {
      if (res.redirected || res.status !== 200) throw new Error(String(res.status));
      return res.text();
    });
    ahead[g] = { h: hNow(g), got: got };
    got.then(warm, function () { if (ahead[g] && ahead[g].got === got) delete ahead[g]; });
  }

  var idle = window.requestIdleCallback
    ? function (fn) { window.requestIdleCallback(fn, { timeout: IDLE_MS * 2 }); }
    : function (fn) { setTimeout(fn, IDLE_MS); };

  /* The pane's markup is in the page: its styles, then its scripts in their order. */
  function run(g, node) {
    var scripts = words(node.getAttribute('data-scripts'));
    scripts.forEach(preload);
    return Promise.all(words(node.getAttribute('data-styles')).map(style)).then(function () {
      return scripts.reduce(function (chain, src) {
        return chain.then(function () { return script(src); });
      }, Promise.resolve());
    }).then(function () {
      ready[g] = true;
      return true;
    });
  }

  function fetchPane(g) {
    // Put in already, where one of its scripts did not come: those that did took hold of it.
    if (inserted[g]) return run(g, inserted[g]);
    var h = hNow(g);
    var pre = ahead[g];
    delete ahead[g];
    var ask = function () { return twice(function () { return fetchText(g, h); }); };
    var text = pre && pre.h === h ? pre.got.catch(ask) : ask();
    return text.then(function (html) {
      if (html === null) return false;
      inserted[g] = window.MM.you.insert(html);
      return run(g, inserted[g]);
    });
  }

  function fetchText(g, h) {
    return request(g, h).then(function (res) {
      if (res.redirected && new URL(res.url, window.location.href).pathname === '/login') {
        window.location.assign(window.MM.api.loginUrl());
        return null;
      }
      if (res.redirected || res.status !== 200) {
        var err = new Error(String(res.status));
        err.refused = res.redirected || res.status === 403;
        throw err;
      }
      return res.text();
    });
  }

  /* Resolves true once the pane is ready, false where there is nothing to show, and null where it
     did not come. */
  function load(g) {
    if (!loads[g]) {
      loads[g] = fetchPane(g).catch(function (err) {
        delete loads[g];
        if (!err || !err.refused) return null;
        window.UIFeedback.error(FAILED);
        refused(g);
        return false;
      });
    }
    return loads[g];
  }

  /* What the server refused is not left on show: the tiles are, else nothing. */
  function refused(g) {
    if (!openNow || paneOf(path) !== g) return;
    if (g !== 'tiles' && g !== 'profile') {
      replaceWith(HOME);
      show(HOME, 'replace');
    } else {
      address.close('you');
    }
  }

  /* What did not come is said where it would stand, the address kept, with a way to ask again. */
  function lost() {
    if (!views.querySelector('.you__lost')) {
      views.appendChild(window.MM.dom.el('div', 'you__lost', [
        window.MM.dom.el('p', null, 'That did not load.'),
        window.MM.dom.el('button', 'btn btn--primary', 'Try again', { type: 'button', 'data-you-retry': '' })
      ], { role: 'alert' }));
    }
    root.classList.remove('is-loading');
    root.classList.add('is-lost');
  }

  /* ── On show ── */

  /* The view of exactly *p*: one that names it, else one whose * stands for its id. */
  function viewFor(p) {
    var exact = views.querySelector('.you-view[data-view="' + p + '"]');
    if (exact) return exact;
    return Array.prototype.find.call(views.querySelectorAll('.you-view'), function (v) {
      var name = v.getAttribute('data-view');
      return name.indexOf('*') !== -1 && new RegExp('^' + name.replace('*', '[^/]+') + '$').test(p);
    }) || null;
  }

  /* The view that shows *p*: its own, else the nearest above it. */
  function viewOf(p) {
    for (var q = p; q; q = q.split('/').slice(0, -1).join('/')) {
      var v = viewFor(q);
      if (v) return v;
    }
    return null;
  }

  function titleOf(p) {
    for (var q = p; q; q = q.split('/').slice(0, -1).join('/')) {
      var said = frames[q] && frames[q].title(p);
      if (said) return said;
    }
    if (p === HOME && !admin) return 'You';
    var v = ready[paneOf(p)] ? viewFor(p) : null;
    return (v && v.getAttribute('data-title')) || rowOf(p).title;
  }

  function seen(node) {
    if (!node || node === document.body || !document.body.contains(node) || !node.getClientRects().length || node.closest('[inert]')) return false;
    return node.checkVisibility ? node.checkVisibility({ visibilityProperty: true }) : window.getComputedStyle(node).visibility !== 'hidden';
  }

  function tell(type, p, back, again) {
    document.dispatchEvent(new CustomEvent(type, { detail: { group: paneOf(p), view: p, path: p, back: back, again: !!again } }));
  }

  /* Where Back leads: the place this entry was stepped to from, else the one above. */
  function backTo() { return entry().mmWas || parentOf(path); }

  function drawBar() {
    var over = overTitle();
    var to = path === HOME ? null : backTo();
    var up = over || to;
    // Faded by a class, as the page's [hidden] would cut it; its label stays while it fades.
    backBtn.classList.toggle('is-off', !up);
    backBtn.inert = !up;
    // On a phone the title's name is too long for the corner.
    if (over) backLabel.textContent = phone.matches ? 'Back' : over;
    else if (to) backLabel.textContent = (!ready[paneOf(to)] && to === entry().mmWas && entry().mmName) || titleOf(to);
    title.textContent = titleOf(path);
  }
  // Open on a phone, the pane is a sheet over the whole screen: the bar under it takes no blur (_nav.css).
  function navSheet() { document.documentElement.classList.toggle('has-nav-sheet', openNow && phone.matches); }
  if (phone.addEventListener) {
    phone.addEventListener('change', function () {
      navSheet();
      if (openNow && path) drawBar();
    });
  }

  /* Once the step has settled: the focus stays on what was pressed if it is still there; else, on
     the way back, it goes to what led to the view left; else to the title. Back and the title, left
     on by the step itself, are not what led anywhere. */
  function keepFocus(prev, to, back) {
    // Under reduced motion every element takes a hair-thin transition (_base.css), so what is in the
    // view coming takes its visibility a frame late; nothing moves when it takes it now. WebKit starts
    // a child's only once its parent's is done, so a level at a time, as deep as the view goes. A
    // longer one is a hide held while its part slides out, and runs on.
    function thin(t) {
      return t.transitionProperty === 'visibility' && t.playState !== 'finished' && t.effect.getComputedTiming().endTime <= 1;
    }
    for (var n = 0; to.getAnimations && n < 64; n++) {
      var late = to.getAnimations({ subtree: true }).filter(thin);
      if (!late.length) break;
      late.forEach(function (t) { t.finish(); });
    }
    var a = document.activeElement;
    if (seen(a) && a !== panel && a !== backBtn && panel.contains(a) && (!back || a !== title)) return;
    var led = null;
    for (var q = back ? prev : null; q && !led; q = q.split('/').slice(0, -1).join('/')) {
      led = Array.prototype.find.call(to.querySelectorAll('[data-you-go="' + q + '"], [data-you-from="' + q + '"], a[href="/?you=' + q + '"]'), seen) || null;
    }
    (led || title).focus({ preventScroll: true });
  }

  /* The view on show goes. */
  function leave(from) {
    if (!from) return;
    from.classList.remove('is-on');
    from.inert = true;
  }

  /* What was waited for is no longer: at once, or, as the view fades in over it, when that is done. */
  function endWait(over) {
    var mine = turn;
    var fade = null;
    function done() {
      if (mine === turn) {
        root.classList.remove('is-loading');
        root.removeAttribute('data-wait');
      }
      // Let go once the wait is down, so the next wait shows its bars whole.
      if (fade) fade.cancel();
    }
    if (over && over.animate && !calm.matches) {
      var how = { duration: FADE_MS, easing: 'ease-out' };
      var skeleton = root.querySelector('.you__wait');
      // Held at nothing until the wait is taken down, or its last frame is drawn whole.
      if (skeleton) fade = skeleton.animate([{ opacity: 1 }, { opacity: 0 }], { duration: how.duration, easing: how.easing, fill: 'forwards' });
      over.animate([{ opacity: 0 }, { opacity: 1 }], how).onfinish = done;
    } else {
      done();
    }
  }

  /* ── Motion ── */

  /* What is drawn in both places travels: a tile grows into its page, and what both mark with the
     same data-v goes from the one to the other. One side of that move, by name. */
  function scene(view, p, otherView, other) {
    var set = {};
    function twins(box) {
      Array.prototype.forEach.call(box.querySelectorAll('[data-v]'), function (n) {
        if (seen(n)) set[n.getAttribute('data-v')] = n;
      });
    }
    function tileIn(box, of) { return box.querySelector('[data-tile="' + paneOf(of) + '"]'); }
    if (p === HOME) {
      var tile = tileIn(view, other);
      if (tile) { twins(tile); set.page = tile; }
      return set;
    }
    twins(view);
    var there = other === HOME ? tileIn(otherView, p) : otherView;
    Object.keys(set).forEach(function (k) {
      if (!there || !there.querySelector('[data-v="' + k + '"]')) delete set[k];
    });
    set.page = views;
    return set;
  }

  function name(set, on) {
    Object.keys(set).forEach(function (k) { set[k].style.viewTransitionName = on ? k : ''; });
  }

  /* A page draws itself from what it asks the server for, after it is put on show. */
  function isDrawn(view, keys) {
    return keys.every(function (k) {
      var n = view.querySelector('[data-v="' + k + '"]');
      var track = n && n.querySelector('.space-bar__track');
      return k === 'page' || !!(n && n.firstChild && !(track && !track.firstChild));
    });
  }

  /* Resolves once *view* has drawn what travels to it, and no later than DRAW_MS: a press never
     waits on the server longer than that. */
  function whenDrawn(view, keys) {
    var until = Date.now() + DRAW_MS;
    return new Promise(function (resolve) {
      (function look() {
        if (isDrawn(view, keys) || Date.now() >= until) resolve();
        else setTimeout(look, 16);
      })();
    });
  }

  /* *swap*, the step from one view to another, as the browser's own transition between them. A page
     seen for the *first* time is given a moment to draw before it is pictured. */
  function transition(from, was, to, p, swap, first) {
    var html = document.documentElement;
    var a = scene(from, was, to, p);
    var b = {};
    name(a, true);
    html.setAttribute('data-vt', was === HOME || p === HOME ? 'grow' : 'page');
    var mine = moving = document.startViewTransition(function () {
      name(a, false);
      swap();
      function picture() {
        var next = scene(to, p, from, was);
        Object.keys(next).forEach(function (k) { if (a[k] || k === 'page') b[k] = next[k]; });
        name(b, true);
      }
      // Only from the tiles: between two pages, what travels was found on both already.
      if (!first || was !== HOME || isDrawn(to, Object.keys(a))) { picture(); return undefined; }
      return whenDrawn(to, Object.keys(a)).then(picture);
    });
    function done() {
      name(b, false);
      if (moving === mine) html.removeAttribute('data-vt');
    }
    // One cut short by the next step settles as refused.
    if (mine.ready) mine.ready.catch(function () {});
    mine.finished.then(done, done);
  }

  function place(was, p, how, back) {
    var to = viewOf(p);
    if (!to) return;
    var from = views.querySelector('.you-view.is-on');
    var mine = turn;
    var first = !to.mmSeen;
    to.mmSeen = true;
    function swap() {
      if (mine !== turn) return;
      if (from !== to) {
        leave(from);
        to.classList.add('is-on');
        to.inert = false;
        window.MM.dom.placed(to, 'mine');
      }
      // A view with a foot that saves: the toasts stand clear of it.
      document.documentElement.classList.toggle('has-you-form', !!to.querySelector('.pf-foot'));
      drawBar();
      // On opening, the view fades in over the skeleton it replaces; else the wait is over.
      endWait(!was && !from && root.classList.contains('is-loading') && !root.hidden ? to : null);
      // After the view's own script has taken the step, as what it hides or makes inert then goes.
      tell('mm:you-shown', p, back);
      var r = keyed(remembers, p);
      if (r && (how === 'pop' || how === 'start')) {
        var value = kept[entryId()] !== undefined ? kept[entryId()] : entry().mmKept;
        if (value !== undefined) r.put(value);
      }
      if (how !== 'start' && was) keepFocus(was, to, back);
      if (p === 'profile') idle(function () { prefetch('activity'); prefetch('tiles'); });
      // The pages whose figures and faces travel from their tiles, one after the other.
      if (p === HOME && admin) idle(function () { prefetch('disk'); idle(function () { prefetch('people'); }); });
    }
    var step = was && from && from !== to && !root.hidden && !calm.matches;
    if (step && document.startViewTransition) { transition(from, was, to, p, swap, first); return; }
    swap();
    if (step && to.animate) to.animate([{ opacity: 0 }, { opacity: 1 }], { duration: FADE_MS, easing: 'ease-out' });
  }

  function reveal(p) {
    openNow = true;
    clearTimeout(hideTimer);
    root.hidden = false;
    panel.style.transform = '';
    void panel.offsetWidth;
    root.classList.add('is-open');
    letPageGo = window.MM.dom.holdPage();
    document.documentElement.classList.add('has-you');
    navSheet();
    window.MM.inertPage.hold(root, function () {
      return ['watch-browse', 'watch-results', 'watch-all'].map(function (id) { return document.getElementById(id); }).filter(Boolean);
    });
    // Only what opened it says so. Safari focuses no button that is clicked, so a Profile opened
    // by nothing else is the profile button's.
    var by = (opener && opener.closest && opener.closest('.profile-btn, .dl-chip')) ||
      (p === 'profile' && document.querySelector('.profile-btn'));
    if (by) by.setAttribute('aria-expanded', 'true');
    panel.focus({ preventScroll: true });
  }

  /* Passwords and keys are typed in the pane, so it is not opened where Google's script may run: the
     page is loaded again on the entry it has, which keeps where Back leads. It is loaded at "/?you=",
     as the server lets the script on that and not on the path the bar shows, and it is wanted once
     the pane is shut. In a timeout, as the step that led here is still writing the address. */
  function loadAnew() {
    setTimeout(function () {
      var at = address.location();
      window.history.replaceState(window.history.state, '', at.pathname + at.search + at.hash);
      window.location.reload();
    }, 0);
  }

  function show(p, how) {
    if (!openNow && window.MM.castSender && window.MM.castSender.touched()) { loadAnew(); return; }
    if (!openNow) reveal(p);
    var was = path;
    var at = entryAt();
    var back = how === 'pop' && !!was && at <= shownAt;
    if (was && paneOf(was) !== paneOf(p)) tell('mm:you-hidden', was, back);
    path = p;
    shownId = entryId();
    shownAt = at;
    var mine = ++turn;
    var g = paneOf(p);
    root.classList.remove('is-lost');
    if (ready[g]) { place(was, p, how, back); return; }
    var on = views.querySelector('.you-view.is-on');
    var settled = false;
    // What waits shows in the place of the view that goes, the focus on the title; at once when the
    // pane opens, else only if the pane has not come in a moment, so most steps move straight on.
    function wait() {
      if (settled || path !== p || mine !== turn) return;
      settled = true;
      drawBar();
      var focusIn = !!on && on.contains(document.activeElement);
      leave(on);
      if (focusIn) title.focus({ preventScroll: true });
      root.setAttribute('data-wait', g);
      root.classList.add('is-loading');
      document.documentElement.classList.remove('has-you-form');
    }
    if (on) setTimeout(wait, WAIT_MS); else wait();
    load(g).then(function (ok) {
      if (path !== p || mine !== turn) return;
      // The view that went is gone for good before it is said.
      if (ok === null) wait();
      settled = true;
      if (ok === null) lost(); else if (ok) place(was, p, how, back); else endWait();
    });
  }

  function hide() {
    if (!openNow) return;
    keep();
    openNow = false;
    var was = path;
    path = null;
    root.classList.remove('is-open', 'is-loading', 'is-lost');
    document.documentElement.classList.remove('has-you', 'has-you-form');
    navSheet();
    window.MM.inertPage.release(root);
    if (letPageGo) letPageGo();
    letPageGo = null;
    var button = document.querySelector('.profile-btn');
    Array.prototype.forEach.call(document.querySelectorAll('.profile-btn, .dl-chip'), function (b) {
      b.setAttribute('aria-expanded', 'false');
    });
    var focus = seen(opener) ? opener : button;
    opener = null;
    if (focus) focus.focus({ preventScroll: true });
    if (was) tell('mm:you-hidden', was, false);
    clearTimeout(hideTimer);
    function away() {
      if (openNow) return;
      root.hidden = true;
      Array.prototype.forEach.call(views.querySelectorAll('.you-view.is-on'), leave);
    }
    // Not in a timeout of 0: a frame may be drawn before it runs.
    if (calm.matches || document.hidden) { away(); return; }
    // The slide starts with the next frame, which a busy page can be longer about than HIDE_MS.
    requestAnimationFrame(function () {
      if (!openNow) hideTimer = setTimeout(away, HIDE_MS);
    });
  }

  /* The view on show is told of again, for what it holds to be read anew; one whose pane did not
     come is asked for again. */
  function reread() {
    if (!openNow) return;
    if (root.classList.contains('is-lost')) show(path, 'replace');
    else if (ready[paneOf(path)]) tell('mm:you-shown', path, false, true);
  }

  /* ── Ways in and out ── */

  function scroller(p) {
    var v = viewOf(p);
    return v && (v.querySelector('.stx__body') || v);
  }

  /* opts.past: what is above *p* is done with, so step back to it where it lies under this entry,
     else put it below the pages above it (use with opts.replace, for where there are none). */
  function go(p, opts) {
    opts = opts || {};
    p = clean(p);
    if (p === TASTE) { openCheckin({ from: 'link', opener: opts.opener }); return; }
    if (!allowed(p)) return;
    opts.opener = opts.opener || document.activeElement; // what has the focus now, should the opening wait
    if (!address.still(function () { go(p, opts); })) return;
    var h = opts.h || '';
    if (!openNow) {
      opener = opts.opener || document.activeElement;
      pushTo(p, null, opts.from, h);
      show(p, 'push');
      return;
    }
    if (p === path && !h) {
      var top = scroller(p);
      if (top && top.scrollTo) top.scrollTo({ top: 0, behavior: calm.matches ? 'auto' : 'smooth' });
      return;
    }
    then(ask(p), function () {
      var from = path;
      var under = entry().mmUnder || [];
      var past = opts.past ? under.lastIndexOf(p) : -1;
      keep();
      if (past !== -1) { window.history.go(past - under.length); return; }
      // Never under it: *p* then takes the entry of the lowest of its own pages.
      var own = under.length;
      while (opts.past && own && under[own - 1].indexOf(p + '/') === 0) own -= 1;
      if (own < under.length) {
        // After address.js's own listener, which has shown that page by then.
        window.addEventListener('popstate', function () { replaceWith(p, h); show(p, 'replace'); }, { once: true });
        window.history.go(own - under.length);
        return;
      }
      if (!opts.replace) pushTo(p, from, opts.from, h);
      // Where the entry before is that place already, a second of it would make Back go nowhere.
      else if (entry().mmWas === p && !h) { window.history.go(-(entry().mmSteps || 1)); return; }
      else replaceWith(p, h);
      show(p, opts.replace ? 'replace' : 'push');
    });
  }

  /* A Promise of whether the pane goes: false when it was already shut or the person kept editing. */
  function close() {
    if (!openNow) return Promise.resolve(false);
    var answer = ask(null);
    then(answer, function () { keep(); address.close('you'); });
    return Promise.resolve(answer);
  }

  /* Back goes back, where the entry before is where it leads; else the place takes this entry. */
  function step(to) {
    then(ask(to), function () {
      keep();
      if (entry().mmWas === to) { window.history.go(-(entry().mmSteps || 1)); return; }
      replaceWith(to);
      show(to, 'pop');
    });
  }

  function back() {
    if (!path) return;
    if (overTitle()) then(ask(null), function () { keep(); window.history.back(); });
    else if (path !== HOME) step(backTo());
  }

  /* The layer's value is the place; Activity's has its filters too, or a step that changes only
     those would tell no page. */
  function placeIn(v) { return v.split('?')[0]; }

  address.layer({
    name: 'you',
    depth: 45,
    params: ['you', 'h'],
    heading: function (v) { return titleOf(placeIn(v)); },
    under: true,
    read: function (here) {
      var p = here.params.get('you');
      if (p === null) return null;
      p = clean(p);
      return p === 'history' ? p + '?' + (here.params.get('h') || '') : p;
    },
    open: function (v, how) {
      var p = placeIn(v);
      if (p === TASTE) {
        // An old link or a step back to it: the pane stays as it was, and the check-in opens.
        setTimeout(function () {
          address.replace(null, openNow && path ? addressOf(path) : address.url({ you: null, h: null }));
          openCheckin({ from: 'link' });
        }, 0);
        return;
      }
      if (!allowed(p)) return;
      // An old or unknown place is shown as the one it lands on, in the bar too.
      if (new URLSearchParams(address.location().search).get('you') !== p) address.replace('you', addressOf(p));
      if (openNow) keep();
      show(p, how);
    },
    close: function () { hide(); },
    leave: function (to) { return ask(to === null ? null : placeIn(to)); }
  });

  root.addEventListener('pointerdown', function (e) { pressedIn = panel.contains(e.target); });
  root.addEventListener('click', function (e) {
    var t = e.target;
    // Closing, the pane still takes the tap, so none goes through to the page; only the profile
    // button, which is under it, gets it, to open the pane again.
    if (!openNow) {
      e.preventDefault();
      var at = profileBtn && profileBtn.getBoundingClientRect();
      if (at && e.clientX >= at.left && e.clientX <= at.right && e.clientY >= at.top && e.clientY <= at.bottom) profileBtn.click();
      return;
    }
    var dragged = pressedIn;
    pressedIn = false;
    // A drag that began in the panel and ended on the veil closes nothing.
    if (t === veil && dragged) return;
    if (t.closest('[data-you-close]')) { close(); return; }
    if (t.closest('[data-you-retry]')) {
      // The button goes with the press.
      title.focus({ preventScroll: true });
      show(path, 'replace');
      return;
    }
    if (t.closest('[data-you-back]')) { back(); return; }
    var to = t.closest('[data-you-go]');
    if (to) {
      e.preventDefault();
      go(to.getAttribute('data-you-go'), { opener: to });
    }
  });

  /* A link to the pane's place steps to it; one that leaves the page from the pane asks first. */
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var link = e.target.closest && e.target.closest('a[href]');
    if (!link || (link.getAttribute('target') || '_self') !== '_self' || link.hasAttribute('download')) return;
    var href = link.getAttribute('href');
    // A hash is a place on the page it is on, but for the disk's old one.
    var to = href.charAt(0) === '#' && !/^#storage/.test(href) ? null : placeOf(href);
    if (to) {
      e.preventDefault();
      if (allowed(to.path)) go(to.path, { h: to.h, opener: link });
      return;
    }
    if (!openNow || !root.contains(link) || href.charAt(0) === '#') return;
    var answer = ask(null);
    if (answer === true) return;
    e.preventDefault();
    answer.then(function (yes) { if (yes) window.location.assign(href); });
  });

  // After the modules' own: a menu, a fold, a dialog or a rename takes its Escape first.
  window.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !openNow || e.defaultPrevented) return;
    e.preventDefault();
    if (path === HOME && !overTitle()) close();
    else back();
  });

  // A form whose script has not taken it would post to Watch.
  window.addEventListener('submit', function (e) {
    var form = e.target;
    if (!e.defaultPrevented && root.contains(form) && !form.hasAttribute('action')) e.preventDefault();
  });

  window.addEventListener('beforeunload', function (e) {
    var g = openNow && path ? keyed(guards, path) : null;
    if (!g || !g.dirty(path, null)) return;
    e.preventDefault();
    e.returnValue = '';
  });

  // A reload leaves the view too.
  window.addEventListener('pagehide', function () { if (openNow) keep(); });

  /* Phones: the screen is pulled down by its bar, or by its content scrolled to the top: what
     scrolls inside the view must be at its top too. */
  window.MMWatch.core.sheetPull({
    panel: panel,
    veil: veil,
    handles: [root.querySelector('.you__grab'), root.querySelector('.you__bar')],
    area: views,
    on: function () { return openNow && phone.matches; },
    top: function (node) { return node.closest && node.closest('.you-view'); },
    close: close
  });

  // The pointer nearing the profile button, or a press or the focus on it, fetches Profile ahead:
  // only then, so a page that never opens it asks for nothing.
  if (profileBtn) {
    ['pointerenter', 'pointerdown', 'focus'].forEach(function (type) {
      profileBtn.addEventListener(type, function () { prefetch('profile'); });
    });
  }

  /* ── What you like ── */

  var checkedIn = false; // once the check-in has been opened, by anyone, it is no longer due by itself
  function openCheckin(opts) {
    checkedIn = true;
    return Promise.all([style(root.getAttribute('data-taste-style')), script(root.getAttribute('data-taste-script'))]).then(function () {
      return window.MMTasteCheckin ? window.MMTasteCheckin.open(opts || {}) : false;
    }, function () {
      if (!opts || opts.from !== 'auto') window.UIFeedback.error(FAILED);
      return false;
    });
  }
  window.MMTaste = { openCheckin: openCheckin };

  function inviteOf() {
    var node = document.getElementById('watch-page-data');
    try { return (node && JSON.parse(node.textContent).taste_invite) || null; } catch (e) { return null; }
  }

  /* The dot on the avatar leads to the same dot on the pane's What you like row (_you.css), so it
     says where to look; the button's aria-label (nav.js) hides its contents, so it is described. */
  var TASTE_SAID = 'What you like changed since you last looked';
  function tasteDot(on) {
    document.documentElement.classList.toggle('taste-moved', on);
    var btn = document.querySelector('.profile-btn');
    var ava = btn && btn.querySelector('.profile-ava');
    var dot = ava && ava.querySelector('[data-taste-dot]');
    if (on && ava && !dot) {
      dot = document.createElement('span');
      dot.className = 'taste-dot';
      dot.id = 'taste-dot';
      dot.setAttribute('data-taste-dot', '');
      dot.innerHTML = '<span class="sr-only">' + TASTE_SAID + '</span>';
      ava.appendChild(dot);
      ava.title = TASTE_SAID;
      btn.setAttribute('aria-describedby', 'taste-dot');
    } else if (!on && dot) {
      dot.remove();
      ava.removeAttribute('title');
      btn.removeAttribute('aria-describedby');
    }
  }

  /* The row the dot leads to sits low in the hub, past the fold on most screens: the first time the
     hub opens it is brought into view, once account.js has shown its section. */
  function bringTasteRow(e) {
    if (!e.detail || e.detail.view !== 'profile') return;
    document.removeEventListener('mm:you-shown', bringTasteRow);
    var until = Date.now() + 3000;
    (function look() {
      var row = document.getElementById('account-row-taste');
      if (!openNow || path !== 'profile') return;
      if (row && row.offsetParent) row.scrollIntoView({ block: 'nearest', behavior: calm.matches ? 'auto' : 'smooth' });
      else if (Date.now() < until) requestAnimationFrame(look);
    })();
  }

  /* Nothing else is on show or under way: Watch as it opens, with no title, panel or dialog over it. */
  var lastTouch = -Infinity;
  ['keydown', 'pointerdown', 'pointermove', 'wheel', 'touchstart', 'touchmove', 'scroll'].forEach(function (type) {
    window.addEventListener(type, function () { lastTouch = Date.now(); }, { passive: true, capture: true });
  });

  function typing() {
    var el = document.activeElement;
    return !!el && (/^(input|textarea|select)$/i.test(el.tagName) || el.isContentEditable);
  }

  function quiet() {
    var here = address.location();
    return !openNow && !typing() && Date.now() - lastTouch >= HANDS_OFF_MS && document.visibilityState === 'visible' && !document.querySelector('dialog[open]') &&
      here.pathname === '/' && !here.search && !here.hash;
  }

  (function invite() {
    var taste = inviteOf();
    if (!taste) return;
    if (taste.state === 'moved') {
      tasteDot(true);
      document.addEventListener('mm:you-shown', bringTasteRow);
    }
    document.addEventListener('mm:taste-seen', function () {
      tasteDot(false);
      document.removeEventListener('mm:you-shown', bringTasteRow);
    });
    if (!taste.auto_open) return;
    function look() {
      if (checkedIn) return;
      if (document.visibilityState !== 'visible') {
        document.addEventListener('visibilitychange', look, { once: true });
      } else if (quiet()) openCheckin({ from: 'auto' });
      else setTimeout(look, RECHECK_MS);
    }
    function later() { setTimeout(look, SETTLE_MS); }
    if (document.readyState === 'complete') later();
    else window.addEventListener('load', later, { once: true });
  })();

  window.MM = window.MM || {};
  window.MM.you = {
    shown: function (name) { return openNow && ofName(path, name); },
    scroller: function (view) { return scroller(view || path || 'profile'); },
    go: go,
    close: close,
    up: function (within) {
      if (!within) back();
      else if (path && path !== HOME) step(parentOf(path));
    },
    retitle: function () {
      if (!openNow || !path) return;
      drawBar();
      address.retitle();
    },
    guard: function (name, def) { guards[name] = def; },
    remember: function (pane, def) { remembers[pane] = def; },
    frame: function (at, def) { frames[at] = def; },
    insert: insert,
    reread: reread
  };
  window.MM.history = window.MM.history || {};
  window.MM.history.address = {
    read: function () { return new URLSearchParams(new URLSearchParams(address.location().search).get('h') || ''); },
    write: function (params, how) {
      var h = hOf(params || {});
      // Each filtering is an entry of its own; Back from it is still where Activity came from.
      if (how !== 'push') { address.replace('you', addressOf('history', h)); return; }
      var before = entry();
      address.push('you', addressOf('history', h));
      if (before.mmWas) note({ mmWas: before.mmWas, mmName: before.mmName, mmSteps: (before.mmSteps || 1) + 1 });
      shownId = entryId();
      shownAt = entryAt();
    }
  };
})();
