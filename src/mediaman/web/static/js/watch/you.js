/* Watch: the pane over Watch that holds Profile, Activity and Settings (templates/_you.html), on MM.you.
 *
 *   MM.you.shown(group)          whether the pane is open on that group: profile, history (Activity) or settings
 *   MM.you.scroller(view)        the element that scrolls that view, in place of the window
 *   MM.you.go(path, {replace, from})
 *                                opens the pane at a path, or steps to it, as one entry of the history;
 *                                *from* names the title whose page it leaves, which the pane's Back leads to
 *   MM.you.close()               a Promise of whether the pane goes (false: kept for unsaved changes)
 *   MM.you.up(within)            one view back within a section that has views of its own; to the title
 *                                its view was opened from, unless *within*
 *   MM.you.retitle()             the bar again, once such a view knows its name
 *   MM.you.guard(group, {dirty(from, to), discard(to), title, body})
 *                                asked before every way out of a view of the group; *to* is the
 *                                path it goes to, null when the pane closes or the page is left.
 *                                *title* and *body* are words, or give them for *to*
 *   MM.you.insert(html)          puts a group's fragment in the pane and gives back its root
 *   mm:you-shown, mm:you-hidden  on document, with detail {group, view}, view being the path
 *   MMTaste.openCheckin({from})
 *                                opens What you like, the check-in over Watch, loading it first:
 *                                profile/taste, as a path, a link or a row of the pane, opens it too
 *   MM.history.address           {read(), write(params, 'push'|'replace')}: Activity's filters, in h
 *
 * The address is /?you=<path>[&h=<Activity's filters>]: the layer 'you' of watch/address.js. Each
 * group's fragment is fetched once per page life, then its styles, then its scripts in order.
 * Profile's is fetched ahead once the pointer nears the profile button, or it is pressed or focused,
 * and Activity's and Settings' once the hub is on show; only put in the pane when it is opened.
 *
 * The check-in opens by itself once, when Watch's page data says mediaman does not know the person
 * yet (taste_invite.auto_open), the page has settled and nothing else is open over it; a portrait a
 * scan rewrote since they last looked puts a dot on the profile button until they do.
 *
 * Needs watch/core.js, watch/address.js, modal-a11y.js, core/dom.js and ui-feedback.js.
 */
(function () {
  'use strict';

  var root = document.getElementById('you');
  var address = window.MMWatch && window.MMWatch.address;
  if (!root || !address) return;

  var PATHS = ['profile', 'profile/picture', 'profile/password', 'profile/plex', 'profile/devices',
    'profile/notifications', 'profile/audio', 'profile/subtitles', 'profile/subtitles/language', 'profile/taste',
    'profile/security', 'profile/security/two-step', 'profile/security/codes', 'profile/claude',
    'history', 'settings', 'settings/overview', 'settings/libraries', 'settings/cleanup', 'settings/downloading',
    'settings/email', 'settings/ai', 'settings/tvs', 'settings/users', 'settings/connections',
    'settings/overview/plex', 'settings/overview/tmdb', 'settings/overview/library', 'settings/overview/nzbget',
    'settings/overview/indexer', 'settings/overview/email', 'settings/overview/address', 'settings/overview/delete',
    'settings/connections/plex', 'settings/connections/tmdb', 'settings/connections/omdb'];
  // Quality & Files' views, below Libraries: the ids in them are the server's, or a draft's.
  var LIBRARIES_VIEW = /^settings\/libraries\/((not-taken\/)?(library-[\w-]{1,64}|title-(movie|tv)-\d{1,18})|choose|paths|not-taken)$/;
  var DOWNLOADING_VIEW = /^settings\/downloading\/(indexer-(new|\d{1,18})|order|nzbget|library-(movie|tv|anime))$/;
  var H_KEYS = ['q', 'user', 'action', 'title', 'since', 'until', 'date', 'page', 'event']; // Activity's own
  var PAGES = { profile: '/account', history: '/history', settings: '/settings' };
  var TITLES = { profile: 'Profile', history: 'Activity', settings: 'Settings' };
  var FAILED = 'That did not load. Try again.';
  var HIDE_MS = 260; // the panel's slide (--dur-slow) and a frame
  var STEP_MS = 250; // a step between views (--dur-slow)
  var FADE_MS = 150; // a view's fade over the wait for it (--dur-fast)
  var WAIT_MS = 150; // a group not yet in that comes within this is stepped to as one that was
  var GONE_MS = 90; // the title a step leaves is gone by then,
  var LAG_MS = 60; // and the new one starts this much after it, so the two are never both legible
  var NUDGE_PX = 12; // how far the bar's words move with a step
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
  var wideMq = window.matchMedia('(min-width: 1000px)');
  var phone = window.matchMedia('(max-width: 699.98px)');

  var openNow = false;
  var path = null; // what is on show
  var opener = null; // what had the focus before the pane opened
  var letPageGo = null;
  var hideTimer = null;
  var loads = {}; // each group's fragment and assets, by group: a Promise of whether it is in
  var ready = {}; // the groups that are in
  var ahead = {}; // each group's fragment fetched ahead, by group: {h, got: Promise of its text}
  var fetched = {}; // each style and script asked for, by its address
  var inserted = {}; // each group's markup once in the page, ready or not
  var guards = {};
  var cameFrom = {}; // the path each entry the pane pushed was stepped to from, by the entry's id
  var asking = null; // the question on show
  var turn = 0; // counts each show, so a group that comes in is placed for the latest only
  var pressedIn = false; // the press that ends in a click began in the panel
  var ghost = null; // drawn in the panel's place while it changes width
  var sizing = []; // the animations of that change, under way

  /* ── Paths and addresses ── */

  function group(p) { return p.split('/')[0]; }
  // Old addresses of what moved. Each names its final place, as this is applied once. Quality &
  // Files' lists for a person to check and its named rules are gone, and so is the Docker card.
  var MOVED = {
    'settings/general': 'settings/connections',
    'settings/integrations': 'settings/connections',
    'settings/integrations/docker': 'settings/connections',
    'settings/integrations/plex': 'settings/connections/plex',
    'settings/integrations/tmdb': 'settings/connections/tmdb',
    'settings/integrations/omdb': 'settings/connections/omdb',
    'settings/integrations/email': 'settings/email',
    'settings/integrations/ai': 'settings/ai',
    'settings/integrations/openai': 'settings/ai',
    'settings/integrations/anthropic': 'settings/ai',
    'settings/newsletter': 'settings/email',
    'profile/email': 'profile/notifications',
    'settings/files': 'settings/libraries',
    'settings/profiles': 'settings/libraries',
    'settings/media': 'settings/libraries',
    'settings/indexers': 'settings/downloading',
    'settings/clients': 'settings/downloading',
    'settings/engine': 'settings/downloading'
  };
  function clean(p) {
    p = String(p || '').replace(/^\/+|\/+$/g, '');
    p = (MOVED[p] || p).replace(/^settings\/files\//, 'settings/libraries/')
      .replace(/^settings\/libraries\/(doubts|turned|new|rules-\d+)(\/.*)?$/, 'settings/libraries');
    return PATHS.indexOf(p) === -1 && !LIBRARIES_VIEW.test(p) && !DOWNLOADING_VIEW.test(p) ? 'profile' : p;
  }
  function allowed(p) { return admin || group(p) !== 'settings'; }
  function wide() { return wideMq.matches; }
  function section(p) { var x = p.split('/'); return x[0] === 'settings' && x[1] ? x[1] : null; }
  /* The place above within a section that has views of its own, else null. */
  function above(p) {
    var x = p.split('/');
    var own = section(p) === 'libraries' || section(p) === 'downloading';
    return own && x.length > 2 ? x.slice(0, -1).join('/') : null;
  }
  function depth(p) {
    if (group(p) === 'profile') return p.split('/').length - 1;
    return (section(p) && !wide() ? 2 : 1) + (above(p) ? p.split('/').length - 2 : 0);
  }
  /* Beside the list, a section's views go back by their own button and the pane's Back still leaves. */
  function parent(p) {
    if (p === 'profile') return null;
    // Devices & TVs is a row of Security too.
    if (p === 'profile/devices' && cameFrom[entryId()] === 'profile/security') return 'profile/security';
    if (group(p) === 'profile') return p.split('/').slice(0, -1).join('/');
    return section(p) && !wide() ? above(p) || 'settings' : 'profile';
  }

  /* The place an old link's hash named. */
  function fromHash(p, hash) {
    var m;
    if (group(p) === 'settings' && (m = /^setg-([a-z]+)$/.exec(hash))) return 'settings/' + m[1];
    if (group(p) === 'settings' && (m = /^intg-([a-z]+)$/.exec(hash))) return 'settings/integrations/' + m[1];
    if (group(p) === 'profile' && hash === 'plex') return 'profile/plex';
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
    var hash = to.hash.replace(/^#/, '');
    var p = { '/account': 'profile', '/history': 'history', '/settings': 'settings' }[to.pathname];
    var h = '';
    if (p === 'history') h = hOf(to.searchParams);
    else if (!p && to.pathname === '/' && to.searchParams.has('you')) {
      p = clean(to.searchParams.get('you'));
      h = to.searchParams.get('h') || '';
    }
    if (!p) return null;
    return { path: clean(fromHash(p, hash) || p), h: h };
  }

  /* The address the page was loaded at, put as the pane has it: an old hash becomes its place,
     an old page of the app (a bookmark, a reload) becomes the pane over Watch as a click on it
     does, and a viewer sent to Settings is left on Watch. */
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

  function entryId() {
    var state = window.history.state;
    return state && state.mm ? state.mm.id : null;
  }

  /* The title whose page this entry was opened from, by name: kept with the entry, so a reload knows it. */
  function overTitle() { return (window.history.state || {}).mmFrom || null; }

  function pushTo(p, was, from, h) {
    address.push('you', addressOf(p, h));
    cameFrom[entryId()] = was;
    if (from) window.history.replaceState(Object.assign({}, window.history.state, { mmFrom: from }), '', window.location.href);
  }

  /* ── The guard ── */

  /* True when nothing is lost; else a Promise of whether the person let it go. */
  function ask(to) {
    var g = openNow && path ? guards[group(path)] : null;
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
    return g === 'history' ? hOf(new URLSearchParams(new URLSearchParams(address.location().search).get('h') || '')) : '';
  }
  function request(g, h) { return window.fetch(PAGES[g] + '?pane=1' + (h ? '&' + h : ''), { credentials: 'same-origin' }); }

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

  /* A group's fragment fetched before it is opened: what fails is let go quietly, to be asked for again. */
  function prefetch(g) {
    if (ready[g] || loads[g] || ahead[g] || !allowed(g)) return;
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

  /* The group's markup is in the page: its styles, then its scripts in their order. */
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

  function fetchGroup(g) {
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
        err.refused = res.redirected;
        throw err;
      }
      return res.text();
    });
  }

  /* Resolves true once the group is ready, false where there is nothing to show, and null where it
     did not come. */
  function load(g) {
    if (!loads[g]) {
      loads[g] = fetchGroup(g).catch(function (err) {
        delete loads[g];
        if (!err || !err.refused) return null;
        window.UIFeedback.error(FAILED);
        refused(g);
        return false;
      });
    }
    return loads[g];
  }

  /* What the server refused is not left on show: Profile is, else nothing, as for Settings. */
  function refused(g) {
    if (!openNow || group(path) !== g) return;
    if (g !== 'profile' && g !== 'settings') {
      address.replace('you', addressOf('profile'));
      show('profile', 'replace');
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

  function viewOf(p) {
    for (var q = p; q; q = q.split('/').slice(0, -1).join('/')) {
      var v = views.querySelector('.you-view[data-view="' + q + '"]');
      if (v) return v;
    }
    return null;
  }

  function titleOf(p) {
    var v = ready[group(p)] ? viewOf(p) : null;
    var frame = above(p) && window.MM.settings && window.MM.settings[section(p)];
    if (v && frame && !wide()) return frame.title(p);
    // A section stands alone on a narrow pane, so it is named; beside the list, the pane is Settings.
    var sec = v && section(p) && !wide() ? v.querySelector('.stx-sec[data-sec="' + section(p) + '"]') : null;
    return (sec && sec.getAttribute('data-title')) || (v && v.getAttribute('data-title')) || TITLES[group(p)];
  }

  function seen(node) {
    if (!node || node === document.body || !document.body.contains(node) || !node.getClientRects().length || node.closest('[inert]')) return false;
    return node.checkVisibility ? node.checkVisibility({ visibilityProperty: true }) : window.getComputedStyle(node).visibility !== 'hidden';
  }

  function tell(type, g, view) {
    document.dispatchEvent(new CustomEvent(type, { detail: { group: g, view: view } }));
  }

  function nudge(px) { return calm.matches || !px ? 'none' : 'translateX(' + px + 'px)'; }

  /* A curve of _tokens.css, so what moves here moves on the curve the stylesheet moves the views on. */
  function curve(name) {
    return window.getComputedStyle(document.documentElement).getPropertyValue(name).trim() || 'ease-out';
  }

  /* New words for the bar: on a step they come from the side the view comes from, once the old,
     leaving the other way, have all but gone. */
  function say(el, text, dir, ghost) {
    if (el.textContent === text) return;
    var was = el.textContent;
    el.textContent = text;
    if (!dir || !el.animate || root.hidden || calm.matches) return;
    var lag = ghost && was ? LAG_MS : 0;
    el.animate([{ opacity: 0, transform: nudge(dir * NUDGE_PX) }, { opacity: 1, transform: nudge(0) }], {
      duration: STEP_MS - lag,
      delay: lag,
      fill: 'backwards',
      easing: curve('--ease-push')
    });
    if (!lag) return;
    Array.prototype.forEach.call(el.parentNode.querySelectorAll('.is-old'), function (n) { n.remove(); });
    var old = document.createElement('span');
    old.className = el.className + ' is-old';
    old.setAttribute('aria-hidden', 'true');
    old.textContent = was;
    el.after(old);
    old.animate([{ opacity: 1, transform: nudge(0) }, { opacity: 0, transform: nudge(-dir * NUDGE_PX) }],
      { duration: GONE_MS, easing: curve('--ease-out'), fill: 'forwards' }).onfinish = function () { old.remove(); };
  }

  function drawBar(p, dir) {
    var over = overTitle();
    var up = over || parent(p);
    // Faded by a class, as the page's [hidden] would cut it; its label stays while it fades.
    backBtn.classList.toggle('is-off', !up);
    backBtn.inert = !up;
    // On a narrow pane the view beside it is called after the title already.
    if (up) say(backLabel, over ? (wide() ? over : 'Back') : titleOf(up), dir, false);
    say(title, titleOf(p), dir, true);
  }
  // Up and the title of a Settings section depend on the width.
  if (wideMq.addEventListener) wideMq.addEventListener('change', function () { if (openNow && path) drawBar(path); });
  // Open on a phone, the pane is a sheet over the whole screen: the bar under it takes no blur (_nav.css).
  function navSheet() { document.documentElement.classList.toggle('has-nav-sheet', openNow && phone.matches); }
  if (phone.addEventListener) phone.addEventListener('change', navSheet);

  /* Once the step has settled: the focus stays on what was pressed if it is still there; else, on
     the way back, it goes to what led to the view left; else to the title. Back and the title, left
     on by the step itself, are not what led anywhere. */
  function keepFocus(prev, to, dir) {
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
    if (seen(a) && a !== panel && a !== backBtn && panel.contains(a) && (dir >= 0 || a !== title)) return;
    var back = null;
    for (var q = dir < 0 ? prev : null; q && !back; q = q.split('/').slice(0, -1).join('/')) {
      back = Array.prototype.find.call(to.querySelectorAll('[data-you-go="' + q + '"], [data-you-from="' + q + '"], a[href="/?you=' + q + '"]'), seen) || null;
    }
    (back || title).focus({ preventScroll: true });
  }

  /* 1 when *p* is deeper than *was*, or as deep and come to by a step forward; -1 on the way back. */
  function dirOf(was, p, how) {
    if (!was) return 0;
    if (how === 'pop' && depth(p) === depth(was)) return -1;
    return depth(p) >= depth(was) ? 1 : -1;
  }

  function frame() {
    if (!ghost) {
      var f = document.createElement('div');
      f.className = 'you__frame';
      f.setAttribute('aria-hidden', 'true');
      ['shade', 'glass', 'edge', 'end'].forEach(function (part) {
        var piece = document.createElement('i');
        piece.className = 'you__frame-' + part;
        f.appendChild(piece);
      });
      var fill = document.createElement('i');
      fill.className = 'you__frame-fill';
      f.querySelector('.you__frame-glass').appendChild(fill);
      root.insertBefore(f, panel);
      ghost = f;
    }
    return ghost;
  }

  function endSizing() {
    sizing.splice(0).forEach(function (a) { a.onfinish = null; a.cancel(); });
    root.classList.remove('is-sizing');
    if (ghost) ghost.classList.remove('is-on');
  }

  /* A step that changes the panel's width from *w0*. Its box is held at the widest width meanwhile and
     a frame drawn in its place, whose left edge and fill move while its right side stays;
     Back keeps to the edge, the title to the middle, and *under*, the view the step's other one
     covers, travels with the edge, so no frame shows a view cut or the panel half empty. With reduced
     motion the panel simply takes its new width. */
  function resize(w0, under, dir) {
    var w1 = panel.offsetWidth;
    if (w0 === w1 || !dir || !panel.animate || root.hidden || calm.matches) return;
    root.classList.add('is-sizing');
    var W = panel.offsetWidth;
    var e0 = W - w0; // how far right of the box's left the frame's left edge is: at first,
    var e1 = W - w1; // and at the end
    var how = { duration: STEP_MS, easing: curve('--ease-push'), fill: 'forwards' };
    var box = panel.getBoundingClientRect();
    function move(el, prop, from, to) {
      if (el) sizing.push(el.animate([prop(from), prop(to)], how));
    }
    function x(px) { return { transform: 'translateX(' + px + 'px)' }; }
    function by(px) { return { translate: px + 'px' }; }
    function draw(f, e) {
      f.classList.add('is-on');
      f.style.top = box.top + 'px';
      f.style.left = box.left + 'px';
      f.style.width = box.width + 'px';
      f.style.height = box.height + 'px';
      move(f.querySelector('.you__frame-edge'), x, e, e1);
      // The fill slides under the glass's rounded clip, so its corners keep their shape and it keeps
      // to the edge on the compositor; the shadow, soft, can take a scale.
      move(f.querySelector('.you__frame-fill'), x, e, e1);
      move(f.querySelector('.you__frame-shade'), function (v) { return { transform: 'scaleX(' + (W - v) / W + ')' }; }, e, e1);
    }
    var old = root.querySelector('.you__title.is-old');
    draw(frame(), e0);
    move(backBtn, by, e0, e1);
    move(title, by, e0 / 2, e1 / 2);
    move(old, by, e0 / 2, e1 / 2);
    if (under) {
      var left = under.offsetLeft;
      move(under, function (e) { return { transform: 'translateX(' + (e - left) + 'px)' }; }, e0, e1);
    }
    sizing[0].onfinish = endSizing;
  }

  /* The view on show goes, to the side a step of *dir* sends it. */
  function leave(from, dir) {
    if (!from) return;
    from.style.setProperty('--dir', -(dir || 1));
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
      var how = { duration: FADE_MS, easing: curve('--ease-out') };
      var skeleton = root.querySelector('.you__wait');
      // Held at nothing until the wait is taken down, or its last frame is drawn whole.
      if (skeleton) fade = skeleton.animate([{ opacity: 1 }, { opacity: 0 }], { duration: how.duration, easing: how.easing, fill: 'forwards' });
      over.animate([{ opacity: 0 }, { opacity: 1 }], how).onfinish = done;
    } else {
      done();
    }
  }

  function place(was, p, how) {
    var to = viewOf(p);
    if (!to) return;
    var from = views.querySelector('.you-view.is-on');
    var dir = dirOf(was, p, how);
    endSizing();
    var w0 = panel.offsetWidth;
    if (from !== to) {
      // It comes from its side, not from wherever it was last left.
      to.style.transition = 'none';
      to.style.setProperty('--dir', dir || 1);
      void to.offsetWidth;
      // Opening, it is in place already as the panel comes.
      if (!dir) to.classList.add('is-on');
      void to.offsetWidth;
      to.style.transition = '';
      leave(from, dir);
      to.classList.add('is-on');
      to.inert = false;
      window.MM.dom.placed(to, 'mine');
    }
    root.classList.toggle('is-wide', to.hasAttribute('data-wide'));
    root.classList.toggle('is-wider', to.hasAttribute('data-wider'));
    // A view with a foot that saves: the toasts stand clear of it (_profile.css).
    document.documentElement.classList.toggle('has-you-form', !!to.querySelector('.yo-foot'));
    drawBar(p, dir);
    // On opening, the view fades in over the skeleton it replaces; else the wait is over.
    endWait(!dir && !from && root.classList.contains('is-loading') && !root.hidden ? to : null);
    if (from !== to) resize(w0, dir > 0 ? from : to, dir);
    // After the view's own script has taken the step, as what it hides or makes inert then goes.
    tell('mm:you-shown', group(p), p);
    if (how !== 'start' && was) keepFocus(was, to, dir);
    if (p === 'profile') idle(function () { prefetch('history'); prefetch('settings'); });
  }

  function reveal() {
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
    var button = document.querySelector('.profile-btn');
    if (button) button.setAttribute('aria-expanded', 'true');
    panel.focus({ preventScroll: true });
  }

  function show(p, how) {
    if (!openNow) reveal();
    var was = path;
    if (was && group(was) !== group(p)) tell('mm:you-hidden', group(was), was);
    path = p;
    var mine = ++turn;
    root.classList.remove('is-lost');
    if (ready[group(p)]) { place(was, p, how); return; }
    var dir = dirOf(was, p, how);
    var on = views.querySelector('.you-view.is-on');
    var settled = false;
    // What waits shows in the place of the view that goes, the focus on the title; at once when the
    // pane opens, else only if the group has not come in a moment, so most steps are pushes.
    function wait() {
      if (settled || path !== p || mine !== turn) return;
      settled = true;
      drawBar(p, dir);
      var focusIn = !!on && on.contains(document.activeElement);
      leave(on, dir);
      if (focusIn) title.focus({ preventScroll: true });
      root.setAttribute('data-wait', group(p));
      root.classList.add('is-loading');
      document.documentElement.classList.remove('has-you-form');
    }
    if (on) setTimeout(wait, WAIT_MS); else wait();
    load(group(p)).then(function (ok) {
      if (path !== p || mine !== turn) return;
      // The view that went is gone for good before it is said.
      if (ok === null) wait();
      settled = true;
      if (ok === null) lost(); else if (ok) place(was, p, how); else endWait();
    });
  }

  function hide() {
    if (!openNow) return;
    openNow = false;
    endSizing();
    var was = path;
    path = null;
    root.classList.remove('is-open', 'is-loading', 'is-lost');
    document.documentElement.classList.remove('has-you', 'has-you-form');
    navSheet();
    window.MM.inertPage.release(root);
    if (letPageGo) letPageGo();
    letPageGo = null;
    var button = document.querySelector('.profile-btn');
    if (button) button.setAttribute('aria-expanded', 'false');
    var back = seen(opener) ? opener : button;
    opener = null;
    if (back) back.focus({ preventScroll: true });
    if (was) tell('mm:you-hidden', group(was), was);
    clearTimeout(hideTimer);
    hideTimer = setTimeout(function () {
      if (openNow) return;
      root.hidden = true;
      Array.prototype.forEach.call(views.querySelectorAll('.you-view.is-on'), function (v) {
        v.classList.remove('is-on');
        v.inert = true;
      });
    }, calm.matches ? 0 : HIDE_MS);
  }

  /* ── Ways in and out ── */

  function go(p, opts) {
    opts = opts || {};
    p = clean(p);
    if (p === TASTE) { openCheckin({ from: 'link', opener: opts.opener }); return; }
    if (!allowed(p)) return;
    var h = opts.h || '';
    if (!openNow) {
      opener = document.activeElement;
      pushTo(p, null, opts.from, h);
      show(p, 'push');
      return;
    }
    if (p === path && !h) return;
    then(ask(p), function () {
      var from = path;
      if (opts.replace) address.replace('you', addressOf(p, h));
      else pushTo(p, from, opts.from, h);
      show(p, opts.replace ? 'replace' : 'push');
    });
  }

  /* A Promise of whether the pane goes: false when it was already shut or the person kept editing. */
  function close() {
    if (!openNow) return Promise.resolve(false);
    var answer = ask(null);
    then(answer, function () { address.close('you'); });
    return Promise.resolve(answer);
  }

  /* Up goes back, where the entry before is where it leads; else it takes this entry's place. */
  function up(to) {
    if (!to && overTitle()) {
      then(ask(null), function () { window.history.back(); });
      return;
    }
    to = to || (path && parent(path));
    if (!to) return;
    then(ask(to), function () {
      if (cameFrom[entryId()] === to) {
        window.history.back();
        return;
      }
      address.replace('you', addressOf(to));
      show(to, 'pop');
    });
  }

  address.layer({
    name: 'you',
    depth: 45,
    params: ['you', 'h'],
    heading: function (p) { return TITLES[group(p)]; },
    under: true,
    read: function (here) {
      var p = here.params.get('you');
      return p === null ? null : clean(p);
    },
    open: function (p, how) {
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
      show(p, how);
    },
    close: function () { hide(); },
    leave: function (to) { return ask(to); }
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
    if (t.closest('[data-you-back]')) { up(); return; }
    var step = t.closest('[data-you-go]');
    if (step) {
      e.preventDefault();
      go(step.getAttribute('data-you-go'), { opener: step });
    }
  });

  /* A link to the pane's place steps to it; one that leaves the page from the pane asks first. */
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var link = e.target.closest && e.target.closest('a[href]');
    if (!link || (link.getAttribute('target') || '_self') !== '_self' || link.hasAttribute('download')) return;
    var href = link.getAttribute('href');
    var to = placeOf(href);
    if (to) {
      e.preventDefault();
      if (allowed(to.path)) go(to.path, { h: to.h });
      return;
    }
    if (!openNow || !root.contains(link) || href.charAt(0) === '#') return;
    var answer = ask(null);
    if (answer === true) return;
    e.preventDefault();
    answer.then(function (yes) { if (yes) window.location.assign(href); });
  });

  // After the modules' own: a menu, a fold or a rename takes its Escape first.
  window.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !openNow || e.defaultPrevented) return;
    e.preventDefault();
    if (overTitle()) up();
    else if (above(path)) up(above(path));
    else if (depth(path) === 2) up();
    else close();
  });

  // A form whose script has not taken it would post to Watch.
  window.addEventListener('submit', function (e) {
    var form = e.target;
    if (!e.defaultPrevented && root.contains(form) && !form.hasAttribute('action')) e.preventDefault();
  });

  window.addEventListener('beforeunload', function (e) {
    var g = openNow && path ? guards[group(path)] : null;
    if (!g || !g.dirty(path, null)) return;
    e.preventDefault();
    e.returnValue = '';
  });

  /* Phones: the sheet is pulled down by its handle or its bar, or by its content scrolled to the top:
     what scrolls inside the view, as Settings' list and section do, must be at its top too. */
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
    shown: function (g) { return openNow && !!path && group(path) === g; },
    scroller: function (view) { return viewOf(view || path || 'profile'); },
    go: go,
    close: close,
    up: function (within) {
      if (path && !within && overTitle()) up();
      else if (path && above(path)) up(above(path));
    },
    retitle: function () { if (openNow && path) drawBar(path); },
    guard: function (g, def) { guards[g] = def; },
    insert: insert
  };
  window.MM.history = window.MM.history || {};
  window.MM.history.address = {
    read: function () { return new URLSearchParams(new URLSearchParams(address.location().search).get('h') || ''); },
    write: function (params, how) {
      var to = addressOf('history', hOf(params || {}));
      if (how === 'push') address.push('you', to);
      else address.replace('you', to);
    }
  };
})();
