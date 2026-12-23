/* Watch page: Recommended for you and Trending this week, which load after the page in place
 * of their skeleton; in Recommended's place, the invitation to check in for someone mediaman
 * does not know yet, and a word when their taste has moved; the badges on their posters, and
 * each person's Refresh of their own picks;
 * the rest of the library rows as they are scrolled;
 * and what each of these rows holds when it is opened as a grid.
 * Needs watch/core.js, watch/address.js, watch/search.js, watch/rows-load.js, watch/making.js and watch/expand.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var address = watch.address;
  var el = core.el;
  var icon = window.MM.dom.icon;
  var byId = core.byId;
  var toArray = core.toArray;
  var safePath = core.safePath;

  var DISCOVER_URL = '/api/watch/discover';
  var RECOMMENDED_URL = '/api/watch/recommended';
  var LIBRARY_URL = '/api/watch/library/';
  var OWN_URL = '/api/watch/picks/refresh';
  var TASTE_URL = '/api/account/taste/portrait';
  var TASTE_UPDATING = 'Your taste is updating';
  var INVITE_URL = '/api/account/taste/invite';
  var SEEN_URL = '/api/account/taste/seen';
  var PORTRAIT_URL = '/api/account/taste/portrait';
  var OWED_URL = '/api/account/taste/picks';
  var SETTINGS_HREF = '/settings#setg-general';
  var NO_KEY = 'New ones need an OpenAI key, set in Settings.';
  var NO_CLAUDE_KEY = 'New ones need a Claude key, set in Settings.';
  var NO_TMDB = 'Connect TMDB in Settings to get picks.';
  var OFF = 'AI isn’t available right now.';
  var REC_TITLE = 'Recommended for you';
  var PICKS_MOST = 100; // the newest picks the grid shows, as the server does
  var DISCOVER_ROWS = [['trending', 'Trending this week']];
  // Rows no longer on the page whose grids an old address still opens.
  var DISCOVER_GRIDS = DISCOVER_ROWS.concat([['popular_movies', 'Popular movies'], ['popular_tv', 'Popular TV']]);
  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$|^(rec|pick)-[0-9]{1,10}$/;
  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var GRID_PAGE = 60;
  var DAY_MS = 86400000;
  var POLL_MS = 3000;
  var POLL_MAX_MS = 30000;
  var MAX_FAILURES = 8;
  var SWAP_FALLBACK_MS = 400; // past the slowest motion token, for an animation that never runs

  /* False, and the page stays, while it holds edits that leaving would lose. */
  function toLogin() {
    if (MM.api.hasUnsavedChanges && MM.api.hasUnsavedChanges()) return false;
    window.location.href = MM.api.loginUrl();
    return true;
  }

  /* A 401: the session ran out, so the login page, not a "Couldn't load". */
  function loggedOut(err) {
    return !!(err && err.status === 401) && toLogin();
  }

  /* What a load gives while the browser leaves for the login page: nothing,
     so the skeleton stays until it does. */
  function never() { return new Promise(function () {}); }

  /* ── Cards ── */

  /* One poster card, the markup of _watch_card.html's card(). The link
     keeps a real address for a new tab; a plain click opens the detail. */
  function card(item) {
    var ref = item && typeof item.ref === 'string' && REF_RE.test(item.ref) ? item.ref : '';
    if (!ref) return null;
    var article = el('article', 'watch-card');
    var link = el('a', 'watch-card__link');
    if (!safePath(item.href)) address.name(ref, item.title, item.year, item.kind);
    link.setAttribute('href', safePath(item.href) || address.path('/#title=' + ref));
    link.setAttribute('data-title-ref', ref);
    if (item.kind === 'movie' || item.kind === 'show') link.setAttribute('data-kind', item.kind);
    if (item.in_library) link.setAttribute('data-in-library', '');
    if (item.tmdb_id > 0) link.setAttribute('data-tmdb-id', String(Number(item.tmdb_id)));
    if (PICK_RE.test(item.pick_ref || '')) link.setAttribute('data-pick-ref', item.pick_ref);
    if (Number.isInteger(item.fit) && item.fit > 0) article.setAttribute('data-fit', String(item.fit));
    var poster = core.posterBox(item);
    var src = safePath(item.poster_url);
    if (src) {
      var img = el('img');
      core.cardPoster(img, src);
      img.setAttribute('alt', '');
      img.setAttribute('loading', 'lazy');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      poster.appendChild(img);
    }
    var scores = core.scores(item);
    if (scores) poster.appendChild(scores);
    poster.appendChild(core.posterTitle(item.title));
    var badge = core.stateBadge(item.download_state, item.download_pct, item.in_library, item.download_says);
    if (badge) poster.appendChild(badge);
    // A pick made since the person's visit before.
    if (item.new && item.ai_pick) poster.appendChild(el('span', 'watch-badge rec-new', 'New'));
    link.appendChild(poster);
    var kind = item.kind === 'movie' ? 'Movie' : 'TV';
    var sub = el('span', 'watch-card__sub', typeof item.year === 'number' ? kind + ' · ' + item.year : kind);
    link.appendChild(item.ai_pick ? pickCaption(sub) : sub);
    article.appendChild(link);
    core.addMarks(article, poster, item);
    return article;
  }

  /* A pick's caption: the row's chip has the words of its icon. */
  function pickCaption(sub) {
    var caption = el('span', 'watch-card__cap');
    var mark = el('span', 'watch-card__ai');
    mark.appendChild(icon('i-sparkles'));
    mark.appendChild(el('span', 'sr-only', 'AI pick, '));
    caption.appendChild(mark);
    caption.appendChild(sub);
    return caption;
  }

  /* A card of the title under another ref (a pick, a result): known by its ids
     where both sides have them, else it prints the same title, kind and year. */
  function sameTitle(link, detail) {
    var marked = link.closest('[data-tmdb-ref]');
    var byId = core.sameById(detail, { ref: link.getAttribute('data-title-ref'), tmdb_ref: marked && marked.getAttribute('data-tmdb-ref') });
    if (byId !== null) return byId;
    if (!detail.title || !detail.kind) return false;
    var title = link.querySelector('.watch-card__title');
    var sub = link.querySelector('.watch-card__sub');
    if (!title || !sub || title.textContent !== detail.title) return false;
    return sub.textContent === (detail.kind === 'movie' ? 'Movie' : 'TV') + (detail.year ? ' · ' + detail.year : '');
  }

  /* A title's state changed (the detail queued it, or a download moved on):
     every card of it on the page shows the new badge. */
  function updateBadges(detail) {
    if (!detail || typeof detail.ref !== 'string') return;
    toArray(document.querySelectorAll('[data-title-ref]')).forEach(function (link) {
      if (link.getAttribute('data-title-ref') !== detail.ref && !sameTitle(link, detail)) return;
      var poster = link.querySelector('.watch-card__poster');
      if (!poster) return;
      var old = poster.querySelector('.watch-badge--state');
      var fresh = core.stateBadge(detail.download_state, detail.download_pct, link.hasAttribute('data-in-library'), detail.download_says);
      if (old && fresh) old.replaceWith(fresh);
      else if (old) old.remove();
      else if (fresh) poster.appendChild(fresh);
    });
  }

  /* ── Rows ── */

  function rowSection(id, title) {
    var section = el('section', 'watch-row');
    section.setAttribute('data-discover-row', id);
    section.setAttribute('data-row-id', id);
    section.appendChild(watch.expand.head(id, title));
    return section;
  }

  function cardsOf(items) {
    return (items || []).map(card).filter(Boolean);
  }

  /* The scrolling strip of cards, or null when none of *items* can be shown. */
  function strip(title, items) {
    var cards = cardsOf(items);
    if (!cards.length) return null;
    var viewport = el('div', 'watch-row__viewport');
    var scroller = el('div', 'watch-row__scroll');
    scroller.setAttribute('tabindex', '0');
    scroller.setAttribute('role', 'region');
    scroller.setAttribute('aria-label', title);
    cards.forEach(function (c) { scroller.appendChild(c); });
    viewport.appendChild(scroller);
    return viewport;
  }

  /* A quiet line in a row's place: nothing to show, or it did not load. */
  function note(text, extra) {
    var p = el('p', 'watch-row__note');
    p.appendChild(el('span', null, text));
    if (extra) p.appendChild(extra);
    return p;
  }

  function failedNote(title, retry) {
    var button = el('button', 'watch-row__retry', 'Try again');
    button.type = 'button';
    button.setAttribute('data-discover-retry', retry);
    var p = note('Couldn’t load ' + title + '.', button);
    p.classList.add('watch-row__note--failed');
    p.setAttribute('role', 'alert');
    return p;
  }

  function startRows(root) {
    // Until it loads; then watch-rows.js starts every row it finds.
    if (watch.rows) toArray(root.querySelectorAll('.watch-row__viewport')).forEach(watch.rows.init);
    var own = root.closest('[data-row-id]');
    (own ? [own] : toArray(root.querySelectorAll('[data-row-id]'))).forEach(watch.expand.row);
    address.putRowsBack(root);
  }

  /* Swap a row's body (its strip or note) for another in place. */
  function swapBody(oldBody, newBody) {
    var done = core.swap(oldBody, newBody);
    startRows(newBody.parentNode || newBody);
    return done;
  }

  /* ── Discover rows ── */

  var loaders = {}; // what loads the rest of each TMDB and library row, by id

  /* The later pages of one TMDB row; of one *kind* ("movie" or "tv") when given. */
  function discoverPages(id, kind) {
    return function (page) {
      return MM.api.get(DISCOVER_URL + '?row=' + id + '&page=' + page).then(function (data) {
        return { cards: ofKind(cardsOf(data.items), kind), next: data.next_page };
      });
    };
  }

  function ofKind(cards, kind) {
    if (kind !== 'movie' && kind !== 'tv') return cards;
    return cards.filter(function (c) {
      return (c.querySelector('.watch-card__link').getAttribute('data-kind') === 'movie') === (kind === 'movie');
    });
  }

  /* A TMDB row's grid goes on from where the row stands, or starts where the row is not here yet. */
  function discoverGrid(at) {
    var loader = at.row && loaders[at.id];
    function from(kind) {
      var pages = discoverPages(at.id, kind);
      if (loader) return { cards: ofKind(at.cards(), kind), next: loader.next(), fetchPage: pages };
      return { cards: [], next: 'first', fetchPage: function (page) { return page === 'first' ? firstOf(at.id, kind) : pages(page); } };
    }
    var made = from(at.sort);
    if (at.id === 'trending') {
      made.sort = { label: 'Show', choose: function (kind) { return from(kind); } };
    }
    return made;
  }

  function firstOf(id, kind) {
    return discover().then(function (data) {
      var row = (data.rows || []).filter(function (r) { return r.id === id; })[0];
      return { cards: row ? ofKind(cardsOf(row.items), kind) : [], next: row ? row.next_page : null };
    });
  }

  function discoverRow(id, title, items, next) {
    var body = strip(title, items);
    if (!body) return null;
    loaders[id] = watch.rowsLoad.start(body, { title: title, next: next, fetchPage: discoverPages(id) });
    var section = rowSection(id, title);
    section.appendChild(body);
    return section;
  }

  function discoverFailed(err) {
    if (loggedOut(err)) return never();
    return DISCOVER_ROWS.map(function (r) {
      var section = rowSection(r[0], r[1]);
      section.appendChild(failedNote(r[1], 'discover'));
      return section;
    });
  }

  var asking = null;

  /* Asked for once for the rows and a grid opened before they are here. */
  function discover() {
    if (!asking) {
      asking = MM.api.get(DISCOVER_URL);
      var done = function () { asking = null; };
      asking.then(done, done);
    }
    return asking;
  }

  /* The three TMDB rows, as sections; a failure gives each its Try again. */
  function loadDiscover() {
    return discover().then(function (data) {
      var titles = {};
      DISCOVER_ROWS.forEach(function (r) { titles[r[0]] = r[1]; });
      return (data.rows || []).map(function (row) {
        return titles[row.id] ? discoverRow(row.id, titles[row.id], row.items, row.next_page) : null;
      }).filter(Boolean);
    }, discoverFailed);
  }

  function retryDiscover(button) {
    button.setAttribute('aria-disabled', 'true');
    button.setAttribute('aria-busy', 'true');
    var failed = toArray(document.querySelectorAll('[data-discover-row]')).filter(function (s) {
      return s.querySelector('[data-discover-retry="discover"]');
    });
    loadDiscover().then(function (fresh) {
      var stillFailed = fresh.some(function (s) { return s.querySelector('.watch-row__note--failed'); });
      if (stillFailed) {
        button.removeAttribute('aria-disabled');
        button.setAttribute('aria-busy', 'false');
        core.toast('Still couldn’t load them. Try again in a moment.', { variant: 'error' });
        return;
      }
      // Read before the swap: a row fading out is inert, so it loses the focus.
      var focused = document.activeElement === button;
      var focusNext = null;
      failed.forEach(function (old) {
        var match = fresh.filter(function (s) {
          return s.getAttribute('data-discover-row') === old.getAttribute('data-discover-row');
        })[0];
        if (!match) { old.remove(); return; }
        core.swap(old, match);
        startRows(match);
        if (!focusNext || old.contains(button)) focusNext = match.querySelector('.watch-row__scroll');
      });
      if (focusNext && focused) core.focusSoftly(focusNext);
    });
  }

  /* ── Your library ── */

  /* The rest of a library row, past the cards the page came with. *more*: the
     order and the size of a grid's page. */
  function libraryPages(kind, more) {
    return function (after) {
      return MM.api.get(LIBRARY_URL + kind + '/row?after=' + encodeURIComponent(after) + (more || '')).then(function (data) {
        return { cards: (data.items || []).map(watch.search.card), next: data.next, total: data.total };
      });
    };
  }

  function startLibrary() {
    toArray(document.querySelectorAll('.watch-row__viewport[data-row-next]')).forEach(function (viewport) {
      loaders[viewport.getAttribute('data-row-kind')] = watch.rowsLoad.start(viewport, {
        title: viewport.querySelector('.watch-row__scroll').getAttribute('aria-label'),
        next: viewport.getAttribute('data-row-next'),
        fetchPage: libraryPages(viewport.getAttribute('data-row-kind'))
      });
    });
  }

  /* A library row's grid: newest first, as the row, it goes on from where that stands. */
  function libraryGrid(at) {
    function pages(sort) { return libraryPages(at.id, '&limit=' + GRID_PAGE + (sort === 'added' ? '' : '&sort=' + sort)); }
    var made = {
      fetchPage: pages(at.sort),
      total: at.drawn ? at.drawn.total : at.row ? Number(at.row.getAttribute('data-row-total')) : 0,
      sort: {
        label: 'Sort',
        choose: function (sort) {
          return pages(sort)('').then(function (page) { return Object.assign(page, { fetchPage: pages(sort) }); });
        }
      }
    };
    if (at.drawn) made.next = at.drawn.next;
    else if (at.sort !== 'added') Object.assign(made, { cards: [], next: '' });
    else Object.assign(made, { cards: at.cards(), next: loaders[at.id] ? loaders[at.id].next() : null });
    return made;
  }

  watch.expand.source('recent', libraryGrid);
  DISCOVER_GRIDS.forEach(function (r) { watch.expand.source(r[0], discoverGrid); });

  /* ── Recommended for you ── */

  var isAdmin = false;
  var tmdbOff = false;
  var rec = null; // { section, body, payload }
  var recLoader = null;
  var timer = null; // of the Refresh that counts down
  var ownBusy = false;
  var ownFailed = false; // the last refresh of the person's own picks made none
  var ownOff = false; // and the AI is not available
  var ownFresh = false; // the one just followed made new ones
  var making = null; // the words shown while they are made
  var ownRefs = ''; // the person's own picks in the latest batch

  /* "6 days", "14 h" or "25 min": how long until *iso*. */
  function waitText(iso) {
    var ms = new Date(iso).getTime() - Date.now();
    if (!(ms > 0)) return '';
    if (ms >= 2 * DAY_MS) return Math.ceil(ms / DAY_MS) + '\u00a0days';
    if (ms >= 3600000) return Math.ceil(ms / 3600000) + '\u00a0h';
    return Math.max(1, Math.ceil(ms / 60000)) + '\u00a0min';
  }

  /* Ready, busy (a turning reel) or cooling down ("Refresh in 6 days"). It is as wide as
     its widest label in every state, so what is beside it stays put. */
  function refreshButton() {
    var button = el('button', 'row-tool row-tool--refresh');
    button.type = 'button';
    button.setAttribute('data-own-refresh', '');
    button.setAttribute('data-widest', 'Refresh in 59 min');
    button.setAttribute('data-narrow', 'In 59 min');
    return button;
  }

  function noKey(payload) { return payload.my_refresh.reason === 'not_configured'; }

  function ownButton() { return rec && rec.section.querySelector('[data-own-refresh]'); }

  function setRefresh(state) {
    var button = ownButton();
    if (!button) return;
    clearTimeout(timer);
    var left = state === 'cooldown' ? waitText(rec.payload.my_refresh.next_available_at) : '';
    var face = { ready: ['i-rotate-right', 'Refresh my picks', 'My picks', 'Refresh my picks'],
      taste: ['i-rotate-right', 'Refresh my picks', 'My picks', 'Refresh my picks. Your taste is updating'],
      busy: [null, 'Refreshing…', 'Making…', 'Making your picks'],
      cooldown: ['i-clock-regular', 'Refresh in ' + left, 'In ' + left, 'Refresh my picks, available in ' + left] }[state];
    button.textContent = '';
    button.classList.toggle('is-busy', state === 'busy');
    button.classList.toggle('is-held', state === 'taste');
    if (state === 'ready') button.removeAttribute('aria-disabled');
    else button.setAttribute('aria-disabled', 'true');
    if (state === 'taste') button.setAttribute('title', TASTE_UPDATING);
    else button.removeAttribute('title');
    button.setAttribute('aria-label', face[3]);
    var drawn = el('span', 'row-tool__face');
    drawn.appendChild(state === 'busy' ? watch.making.reel() : icon(face[0]));
    drawn.appendChild(el('span', 'row-tool__long', face[1]));
    drawn.setAttribute('data-narrow', face[2]);
    button.appendChild(drawn);
    // The clock counts down by itself; once it runs out Refresh is back.
    if (state === 'cooldown') timer = setTimeout(drawOwn, 60000);
  }

  /* The batches older than the one the row of *payload* starts at. */
  function olderPicks(payload) {
    var ids = payload.batches.map(function (b) { return b.id; });
    var start = payload.batch;
    function gone(err) { if (!err || err.status !== 404) throw err; }
    function page(older) { return { cards: cardsOf(older.items), next: older.next_batch }; }
    function skip(batch) {
      var after = ids.indexOf(batch) + 1;
      return after && after < ids.length ? load(ids[after]) : { cards: [], next: null };
    }
    function load(batch) {
      return fetchRec(batch, start).then(page, function (err) {
        gone(err);
        // With no start the second request would repeat the first.
        if (!start) return skip(batch);
        // Deleted meanwhile: the one the row starts at, so it starts at this one now, or this one.
        return fetchRec(batch).then(function (older) {
          start = batch;
          return page(older);
        }, function (err) {
          gone(err);
          return skip(batch);
        });
      });
    }
    return load;
  }

  function recBody(payload) {
    if (recLoader) recLoader.stop();
    recLoader = null;
    var body = payload.enabled ? strip(REC_TITLE, byFit(payload.items || [])) : null;
    if (body) {
      recLoader = watch.rowsLoad.start(body, { title: REC_TITLE, next: payload.next_batch, fetchPage: olderPicks(payload) });
      return body;
    }
    if (!payload.enabled) {
      var link = el('a', 'watch-row__link', 'Turn them on in Settings');
      link.setAttribute('href', SETTINGS_HREF);
      return note('Recommendations are switched off.', link);
    }
    var none = noPicks(payload);
    var go = null;
    if (none.checkin) {
      go = el('button', 'watch-row__retry', 'Get to know you');
      go.type = 'button';
      go.setAttribute('data-taste-checkin', '');
    }
    var said = note('No picks yet. ' + none.text, go);
    said.setAttribute('data-no-picks', '');
    return said;
  }

  /* When picks held back from the person may be made: today, tomorrow or on a day, at a time. */
  function whenHeld(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return '';
    var time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    var days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date(Date.now()).setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'today at ' + time;
    if (days === 1) return 'tomorrow at ' + time;
    return 'on ' + MM.dom.day(d) + ' at ' + time;
  }

  /* What Recommended says with no picks, after "No picks yet", and whether it offers the check-in.
     Someone who answered the check-in while their picks were held is told where they stand. */
  function noPicks(payload) {
    if (invite && invite.state === 'held') {
      var held = invite.held || {};
      var at = held.reason === 'off' || held.reason === 'disabled' || !held.until ? '' : whenHeld(held.until);
      return { text: 'Your answers are kept. ' + (at ? 'New picks can be made for you ' + at + '.' : 'New picks can’t be made for you just now.') };
    }
    if (!payload.my_refresh || payload.my_refresh.reason !== 'not_enough_plays') {
      return { text: 'Play a few titles, or tell mediaman what you like.' };
    }
    if (!window.MMTaste) return { text: 'Play a few titles and your own start here.' };
    // Answers to the check-in make picks too.
    return { text: 'Tell mediaman what you like, and your own start here.', checkin: true };
  }

  /* Recommended's grid: the picks of every batch in one list, each title once, best for you,
     newest first or A to Z; no more than the server's newest hundred. Opened from the row newest
     first, it starts with the row's cards and adds the rest after them. Another order puts in
     order what it holds. */
  function recGrid(at) {
    var empty = { title: 'No recommendations yet', link: 'Back to all rows', href: '/' };
    var numbered = 0;
    var asked = null; // the page still to come, once asked for: a promise of its cards
    var took = false; // the grid's loader has put that page in
    function every() { return MM.api.get(RECOMMENDED_URL + '?flat=1'); }
    function number(cards) {
      cards.forEach(function (c) { c.setAttribute('data-order', numbered++); });
      return cards;
    }
    function listed(payload) { return number(cardsOf(payload.items)); }
    function ordered(cards, sort) {
      if (sort === 'az') return watch.expand.byTitle(cards);
      var at = -1;
      // A card put back from the row has no number: it stays after the one it follows.
      var newest = cards.map(function (c) {
        var n = c.getAttribute('data-order');
        at = n === null ? at + 0.5 : Number(n);
        return { card: c, at: at };
      }).sort(function (a, b) { return a.at - b.at; }).map(function (x) { return x.card; });
      return sort === 'best' ? byFit(newest) : newest;
    }
    /* Best for you: by the rank the server gives each pick, those without one after, as they come. */
    function byFit(cards) {
      return cards.map(function (c, i) {
        var fit = Number(c.getAttribute('data-fit'));
        return { card: c, fit: fit > 0 ? fit : Infinity, i: i };
      }).sort(function (a, b) { return (a.fit === b.fit ? 0 : a.fit - b.fit) || a.i - b.i; }).map(function (x) { return x.card; });
    }
    /* For newest first, a card put back from the row stands between those around it there. */
    function rowOrder(card, all) {
      var inRow = at.cards().map(titleOf);
      var orders = new Map(all.filter(function (c) { return c !== card && c.getAttribute('data-order') !== null; })
        .map(function (c) { return [titleOf(c), Number(c.getAttribute('data-order'))]; }));
      var i = inRow.indexOf(titleOf(card));
      var before = null;
      var after = null;
      for (var b = i - 1; b >= 0 && before === null; b--) if (orders.has(inRow[b])) before = orders.get(inRow[b]);
      for (var a = i + 1; i >= 0 && a < inRow.length && after === null; a++) if (orders.has(inRow[a])) after = orders.get(inRow[a]);
      if (before === null && after === null) return 0;
      // With one side not in the row, it still goes before the grid's next card, or after its last.
      var known = Array.from(orders.values());
      if (after === null) after = Math.min.apply(null, known.filter(function (n) { return n > before; }).concat(before + 2));
      if (before === null) before = Math.max.apply(null, known.filter(function (n) { return n < after; }).concat(after - 2));
      return (before + after) / 2;
    }
    function page(load) {
      if (!asked) asked = load().catch(function (err) { asked = null; throw err; });
      return asked;
    }
    function make(load, cards, next, top) {
      return { cards: cards, next: next, empty: empty, lead: top,
        place: function (all, sort, card) {
          // Numbered whatever the order, so that Latest has it where the row does after any other.
          if (card && card.getAttribute('data-order') === null) card.setAttribute('data-order', rowOrder(card, all));
          return sort === 'added' ? null : ordered(all, sort);
        },
        fetchPage: function () {
          return page(load).then(function (fresh) {
            took = true;
            return { cards: ordered(fresh, at.sort), next: null };
          });
        },
        // *held*: what the grid holds once the page is in, so a card taken out meanwhile stays out.
        sort: { label: 'Sort', choose: function (id, _of, held) {
          return page(load).then(function (fresh) {
            // The loader puts the page in a step after it comes: read the grid once it has.
            return new Promise(function (done) { setTimeout(function () { done(fresh); }); });
          }).then(function (fresh) {
            var have = held();
            if (!took) {
              var titles = new Set(have.map(titleOf));
              have = have.concat(fresh.filter(function (c) { return !titles.has(titleOf(c)); }));
            }
            return { cards: ordered(have, id), next: null };
          });
        } } };
    }
    if (at.row && rec && rec.payload.batch && at.sort !== 'az') {
      var top = bestFits(rec.payload);
      var most = PICKS_MOST;
      var total = (rec.payload.items || []).length;
      var cards = number(at.cards().slice(0, most));
      var had = new Set(cards.map(titleOf));
      var rest = function () {
        return every().then(function (p) {
          // What is back in the row since the grid opened is in the grid too.
          at.cards().forEach(function (c) { had.add(titleOf(c)); });
          return listed(p).filter(function (c) { return !had.has(titleOf(c)); }).slice(0, Math.max(0, most - cards.length));
        });
      };
      if (at.sort !== 'best') return make(rest, cards, 'rest', top.length ? lead(top, total, rec.payload) : null);
      // By rank the rest cannot follow the row's picks: it comes in among them, in one go.
      return Object.assign(make(rest, ordered(cards, 'best'), null, top.length ? lead(top, total, rec.payload) : null), {
        waiting: true,
        later: function () {
          return page(rest).then(function (fresh) {
            // The row as it is now, less what was taken out meanwhile, plus what was put back.
            var order = new Map(cards.map(function (c) { return [titleOf(c), c.getAttribute('data-order')]; }));
            var row = at.cards().slice(0, most);
            row.forEach(function (c) { if (order.has(titleOf(c))) c.setAttribute('data-order', order.get(titleOf(c))); });
            return { cards: ordered(row.concat(fresh), 'best'), next: null };
          });
        }
      });
    }
    var room = lead([]);
    return make(function () {
      return visit().then(function (payload) {
        return payload.batch ? every() : payload;
      }).then(function (payload) {
        if (payload.enabled && !payload.batch) {
          // As the home's row says it, and with the check-in where the row offers it.
          var none = noPicks(payload);
          empty.title = 'No picks yet';
          empty.text = none.text;
          if (none.checkin || (invite && invite.state === 'unknown' && window.MMTaste)) empty.checkin = 'Get to know you';
          // As the home's row has What you like beside its words.
          else if (window.MMTaste) empty.checkin = WHAT_YOU_LIKE;
        }
        var top = payload.batch ? bestFits(payload) : [];
        var all = payload.batch ? listed(payload).slice(0, PICKS_MOST) : [];
        fillLead(room, top, all.length, payload);
        return all;
      }, function (err) {
        fillLead(room, []);
        throw err;
      });
    }, [], 'first', room);
  }

  /* A card's title, as no two cards of the picks share one. */
  function titleOf(card) {
    var link = card.querySelector('[data-title-ref]');
    return link.getAttribute('data-kind') + (link.getAttribute('data-tmdb-id') || link.textContent);
  }

  /* ── The top picks ── */

  var TOP_MOST = 10; // the most the top row is given; it shows as many as fit

  /* The best of the picks, to stand large over the grid: by the rank of fit the server gives each,
     those with no rank after in the order they come. Never the visit's spotlight first, which
     changes at each visit: the row's order holds from one to the next. */
  function bestFits(payload) {
    return byFit((payload.items || []).filter(function (i) { return PICK_RE.test(i.pick_ref || ''); })).slice(0, TOP_MOST);
  }

  /* *items* by the rank of fit the server gives each, those with none after in the order they
     come: the home's row and Recommended's page put the picks in one order. */
  function byFit(items) {
    return items.map(function (item, i) {
      var fit = Number.isInteger(item.fit) && item.fit > 0 ? item.fit : Infinity;
      return { item: item, fit: fit, i: i };
    }).sort(function (a, b) { return (a.fit === b.fit ? 0 : a.fit - b.fit) || a.i - b.i; })
      .map(function (x) { return x.item; });
  }

  /* Where the top picks stand over the grid: drawn at once when they are known, else their room
     is held until they are, and given back when there are none. *total*: how many picks there are. */
  function lead(top, total, payload) {
    var room = el('div', 'rec-top-room');
    if (!watch.topPicks) return room;
    room.appendChild(intro());
    if (top.length) {
      fillLead(room, top, total, payload);
    } else {
      room.classList.add('is-waiting');
      room.appendChild(el('div', 'rec-top-held skel'));
      hold(room);
    }
    return room;
  }

  var TOP_GAP = 16; // the top row's gap, as _watch_browse.css sets it

  /* The waiting room held as tall as the row will be: its cards, as many as fit at --top-w, share
     the width, so are taller than --top-w says. */
  function hold(room) {
    if (!window.ResizeObserver) return;
    var probe = room.appendChild(el('div', 'rec-top-probe'));
    probe.setAttribute('aria-hidden', 'true');
    var watching = new window.ResizeObserver(function () {
      if (!room.classList.contains('is-waiting')) {
        watching.disconnect();
        probe.remove();
        return;
      }
      var width = room.clientWidth;
      var base = probe.getBoundingClientRect().width;
      if (!(width > 0 && base > 0)) return;
      var fit = Math.max(1, Math.floor((width + TOP_GAP + 0.5) / (base + TOP_GAP)));
      room.style.setProperty('--top-card-w', Math.min((width + TOP_GAP) / fit - TOP_GAP, base * 1.5) + 'px');
    });
    watching.observe(room);
  }

  /* Over the top picks: that they are the person's alone, how many are new, and the way to What
     you like, which shapes them. */
  function intro() {
    var line = el('p', 'rec-intro');
    line.appendChild(core.aiLabel('Only you see these'));
    line.appendChild(el('span', 'rec-intro__text'));
    var you = window.MM.you;
    if (window.MMTaste || (you && you.go)) {
      var taste = line.appendChild(el('button', 'rec-intro__taste'));
      taste.type = 'button';
      taste.appendChild(el('span', null, 'What you like'));
      taste.appendChild(icon('i-chevron-right'));
      taste.addEventListener('click', function () {
        if (window.MMTaste) window.MMTaste.openCheckin({ from: 'link' });
        else you.go('profile/taste');
      });
    }
    return line;
  }

  /* The intro's words, once the picks are known: how many came since the person's last visit. */
  function drawIntro(line, payload) {
    var text = line && line.querySelector('.rec-intro__text');
    if (!text) return;
    var fresh = ((payload && payload.items) || []).filter(function (i) { return i.new === true; }).length;
    text.textContent = '';
    if (!fresh) { text.textContent = 'Ranked by how well each fits you'; return; }
    text.appendChild(el('b', null, fresh + ' new'));
    text.appendChild(document.createTextNode(' since your last visit'));
  }

  function fillLead(room, top, total, payload) {
    room.classList.remove('is-waiting');
    room.style.removeProperty('--top-card-w');
    var held = room.querySelector('.rec-top-held');
    if (held) held.remove();
    var refs = [];
    // The grid keeps every pick, as how many the row holds changes with the width: its cards of
    // those the row shows are hidden, again as the grid fills and is sorted.
    function mark() {
      var host = room.parentNode;
      if (!host) return;
      toArray(host.querySelectorAll('.watch-grid > .watch-card')).forEach(function (c) {
        var link = c.querySelector('[data-pick-ref]');
        c.classList.toggle('is-in-top', !!link && refs.indexOf(link.getAttribute('data-pick-ref')) >= 0);
      });
    }
    var spot = top.length && watch.topPicks ? watch.topPicks.node(top, {
      more: 'More picks',
      shown: function (shown) {
        refs = shown;
        mark();
        spot.setMore((total || top.length) - shown.length);
      }
    }) : null;
    if (!spot) { room.remove(); return; }
    drawIntro(room.querySelector('.rec-intro'), payload);
    room.appendChild(spot);
    var watching = window.MutationObserver ? new window.MutationObserver(function () {
      if (!room.isConnected) { watching.disconnect(); return; }
      mark();
    }) : null;
    // Once the room is in the grid's page, its cards are there to be watched.
    setTimeout(function () {
      if (watching && room.parentNode) watching.observe(room.parentNode, { childList: true, subtree: true });
      mark();
    });
  }

  watch.expand.source('recommended', recGrid);

  /* ── A person's own picks ── */

  function ownOf(payload) {
    return (payload.items || []).filter(function (i) { return i.own; }).map(function (i) { return i.pick_ref; }).join(' ');
  }

  function latestOf(payload) { return payload.batches.length ? payload.batches[0].id : null; }

  /* Whether the person may have their picks made: ready, busy, cooldown, or none
     (nothing they do here would change it). */
  function ownState(mine) {
    if (ownBusy || mine.running) return 'busy';
    if (!mine.available) {
      if (mine.reason !== 'wait' && mine.reason !== 'daily_limit') return 'none';
      if (waitText(mine.next_available_at)) return 'cooldown';
    }
    // Picks made now would come from the portrait that is being replaced.
    return rec.payload.taste_updating === true ? 'taste' : 'ready';
  }

  function ownText(payload, state) {
    var mine = payload.my_refresh;
    if (state === 'busy') return 'Making your picks. It can take a minute or two.';
    if (payload.taste_updating) return 'Updating your taste…';
    if (mine.reason === 'daily_limit' && state === 'cooldown') return 'That’s all the refreshes for now.';
    // With none, the row says how they come.
    if (mine.reason === 'not_enough_plays') return (payload.items || []).length ? 'From what you told mediaman.' : '';
    if (mine.reason === 'not_configured' && isAdmin) return tmdbOff ? NO_TMDB : mine.provider === 'Claude' ? NO_CLAUDE_KEY : NO_KEY;
    if (mine.reason === 'unavailable') return OFF;
    if (mine.reason === 'paused') return 'New picks are paused until ' + (mine.resumes || 'next month') + '.';
    if (mine.reason === 'off') return (ownOf(payload) ? 'From your plays. ' : '') + 'New picks on request are turned off.';
    if (ownFailed) return ownOff ? OFF : 'Couldn’t make new ones.' + (state === 'ready' ? ' Try again.' : '');
    if ((payload.items || []).length) return 'From your plays.';
    return state === 'ready' ? 'Refresh for your own.' : '';
  }

  /* The line under the heading: what these are, the person's own Refresh, and the way to What you
     like, which shapes their picks. */
  function ownLine() {
    var line = el('div', 'rec-line');
    line.appendChild(core.aiLabel('AI picks'));
    var text = el('span', 'rec-line__text');
    text.setAttribute('role', 'status');
    line.appendChild(text);
    var you = window.MM.you;
    if (window.MMTaste || (you && you.go)) {
      var taste = el('button', 'rec-line__taste');
      taste.type = 'button';
      taste.appendChild(icon('i-sliders', 'rec-line__taste-ico'));
      taste.appendChild(el('span', 'rec-line__taste-word'));
      taste.appendChild(icon('i-chevron-right', 'rec-line__taste-chev'));
      taste.addEventListener('click', function () {
        if (window.MMTaste) window.MMTaste.openCheckin({ from: 'link' });
        else you.go('profile/taste');
      });
      line.appendChild(taste);
    }
    return line;
  }

  function drawTaste(line) {
    var taste = line.querySelector('.rec-line__taste');
    if (taste) taste.querySelector('.rec-line__taste-word').textContent = 'What you like';
  }

  /* While picks are made the line's words are for a screen reader alone, and others change beside
     them; new picks end these with a word of their own. */
  function drawMaking(line, said, busy) {
    function hide() {
      making.stop();
      making.node.remove();
      making = null;
      said.classList.remove('sr-only');
    }
    line.classList.toggle('is-making', busy);
    if (busy) {
      ownFresh = false;
      if (making && !making.ending()) return;
      if (making) hide();
      making = watch.making.start({ few: rec.payload.few_ratings === true });
      said.classList.remove('fade-in');
      said.classList.add('sr-only');
      said.after(making.node);
    } else if (making && !ownFresh) {
      hide();
    } else if (making && !making.ending()) {
      making.end('Here they are.', function () {
        hide();
        said.classList.add('fade-in');
      });
    }
  }

  /* No invitation to check in on a portrait that is being replaced; it is back once that is done. */
  function waitStrips() {
    toArray(rec.section.querySelectorAll('.rec-strip')).forEach(function (n) { n.hidden = rec.payload.taste_updating === true; });
  }

  function drawOwn() {
    var line = rec && rec.section.querySelector('.rec-line');
    if (!line) return;
    var state = ownState(rec.payload.my_refresh);
    var button = ownButton();
    var said = line.querySelector('.rec-line__text');
    var none = rec.body && rec.body.hasAttribute('data-no-picks') ? rec.body : null;
    var says = ownText(rec.payload, state) || (none ? none.firstChild.textContent : '');
    // With nothing else to say, the line says there are no picks, and the row keeps only its button.
    if (none) {
      var folded = says === none.firstChild.textContent;
      none.firstChild.hidden = folded;
      none.hidden = folded && !none.querySelector('button');
    }
    if (said.textContent !== says) {
      // The toast tells of new picks.
      if (state !== 'busy' && making && ownFresh) said.setAttribute('aria-live', 'off');
      else said.removeAttribute('aria-live');
      said.textContent = says;
    }
    drawMaking(line, said, state === 'busy');
    line.classList.toggle('is-taste', state !== 'busy' && rec.payload.taste_updating === true);
    if (rec.payload.taste_updating === true) followTaste();
    waitStrips();
    drawTaste(line);
    if (state === 'none') {
      var focused = button && document.activeElement === button;
      if (button) button.remove();
      var row = focused && rec.section.querySelector('.watch-row__scroll');
      if (row) core.focusSoftly(row);
      return;
    }
    if (!button) line.insertBefore(refreshButton(), line.querySelector('.rec-line__taste'));
    setRefresh(state);
    if (!ownBusy && rec.payload.my_refresh.running) followOwn(false);
  }

  function ownError(message) {
    ownBusy = false;
    rec.payload.my_refresh = { available: true, reason: null, next_available_at: null, running: false };
    drawOwn();
    core.toast(message, { variant: 'error' });
  }

  /* Have the person's own picks made again: once a week, and only when the server says so. */
  function refreshOwn(button) {
    if (ownBusy || button.getAttribute('aria-disabled') === 'true') {
      var left = !ownBusy && waitText(rec.payload.my_refresh.next_available_at);
      if (left) core.toast('Your picks can be refreshed again in ' + left + '.');
      else if (!ownBusy && rec.payload.taste_updating) core.toast(TASTE_UPDATING + '. Your picks can be refreshed once it is done.');
      return;
    }
    ownBusy = true;
    ownFailed = false;
    drawOwn();
    MM.api.post(OWN_URL).then(function () { followOwn(true); }, function (err) {
      if (loggedOut(err)) return;
      var data = (err && err.data) || {};
      if (data.error === 'running') { followOwn(false); return; }
      if (err && (err.status === 409 || (err.status === 429 && data.next_available_at))) {
        ownBusy = false;
        rec.payload.my_refresh = { available: false, reason: data.error, running: false, next_available_at: data.next_available_at };
        drawOwn();
        return;
      }
      ownError(MM.api.messageOf(err, 'Couldn’t refresh your picks. Try again.'));
    });
  }

  /* Follow the making of the person's picks to its end. *mine*: started here; a
     scan can be making them too, and then the status says nothing of how it went. */
  function followOwn(mine) {
    ownBusy = true;
    drawOwn();
    follow(OWN_URL, function (st) {
      if (st.status === 'running') return false;
      fetchRec(null).then(function (payload) {
        var own = ownOf(payload);
        var changed = own !== ownRefs || latestOf(payload) !== latestOf(rec.payload);
        var fresh = !!own && own !== ownRefs;
        ownFresh = fresh;
        ownBusy = false;
        ownFailed = !fresh && !payload.my_refresh.running && (st.status === 'failed' || (mine && st.status !== 'done'));
        ownOff = ownFailed && st.error === 'unavailable';
        if (changed) {
          updateRec(payload);
        } else {
          rec.payload.my_refresh = payload.my_refresh;
          drawOwn();
        }
        if (fresh) core.toast('Your new picks are in.', { variant: 'success' });
        else if (ownOff) core.toast(OFF, { variant: 'error' });
        else if (ownFailed) core.toast('Couldn’t make new picks for you.' + (payload.my_refresh.available ? ' Try again.' : ''), { variant: 'error' });
      }).catch(function (err) {
        if (!loggedOut(err)) ownError('Your picks may have changed, but they didn’t load. Reload the page to see them.');
      });
      return true;
    }, ownError);
  }

  /* ── The person's taste portrait being made again ── */

  // Asked every 4 s for three minutes, then every 20 s, to ten minutes in all.
  var TASTE_QUICK_POLLS = 45;
  var TASTE_POLLS = 66;
  var TASTE_FAILURES = 3;
  var TASTE_GAP_MS = 3000;
  var tasting = false;

  /* The line stops saying it, and says what it said before. */
  function tasteOver() {
    tasting = false;
    if (!rec) return;
    rec.payload.taste_updating = false;
    drawOwn();
  }

  /* The portrait is made: the picks are read again, in the row that is there. Picks the portrait
     calls for begin a moment after it, so once more a little later when they have not yet. */
  function tasteMade(again) {
    fetchRec(null).then(function (payload) {
      tasting = false;
      if (!rec) return;
      var changed = ownOf(payload) !== ownRefs || latestOf(payload) !== latestOf(rec.payload);
      if (changed) {
        updateRec(payload);
      } else {
        rec.payload.my_refresh = payload.my_refresh;
        rec.payload.taste_updating = payload.taste_updating === true;
        drawOwn();
      }
      if (again && !changed && !payload.my_refresh.running) setTimeout(MM.api.poll(function () { tasteMade(false); }), TASTE_GAP_MS);
    }, function (err) {
      if (!loggedOut(err)) tasteOver();
    });
  }

  /* Ask how it goes while Recommended says it is being made, and stop when it is made, the AI is
     off, nobody can tell, or it has been too long. */
  function followTaste() {
    if (tasting) return;
    tasting = true;
    var polls = 0, failures = 0;
    function later() { setTimeout(MM.api.poll(ask), polls < TASTE_QUICK_POLLS ? 4000 : 20000); }
    function ask() {
      if (!rec || !rec.payload.taste_updating) { tasting = false; return; }
      if (document.hidden) { later(); return; }
      polls += 1;
      MM.api.get(TASTE_URL).then(function (st) {
        failures = 0;
        if (!st || st.available === false) tasteOver();
        else if (!st.updating) tasteMade(true);
        else if (polls >= TASTE_POLLS) tasteOver();
        else later();
      }, function (err) {
        if (loggedOut(err)) return;
        failures += 1;
        if (failures >= TASTE_FAILURES) tasteOver(); else later();
      });
    }
    later();
  }

  /* ── The check-in, in Recommended's place ── */

  var invite = null; // page_data.taste_invite: { state: 'unknown' | 'held' | 'owed' | 'moved' | null, held }
  var WHAT_YOU_LIKE = 'What you like';

  function checkIn(from) { if (window.MMTaste) window.MMTaste.openCheckin({ from: from || 'invite' }); }

  /* For someone mediaman does not know yet and who has no picks: the invitation, where their
     picks will be. *fan*: the addresses of a few posters to fan behind it. */
  function invitation(fan) {
    var section = el('section', 'watch-row rec-ci');
    section.setAttribute('data-discover-row', 'recommended');
    section.setAttribute('data-row-id', 'recommended');
    section.setAttribute('aria-labelledby', 'rec-ci-title');
    var head = section.appendChild(el('div', 'watch-row__head'));
    head.appendChild(el('h2', 'watch-row__title', REC_TITLE));
    var box = section.appendChild(el('div', 'rec-ci__box'));
    var pics = box.appendChild(el('div', 'rec-ci__fan'));
    pics.setAttribute('aria-hidden', 'true');
    fan.slice(0, 3).forEach(function (src) {
      var img = el('img');
      img.setAttribute('src', src);
      img.setAttribute('alt', '');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      pics.appendChild(el('span')).appendChild(img);
    });
    var body = box.appendChild(el('div', 'rec-ci__body'));
    var kick = body.appendChild(el('p', 'rec-ci__kick'));
    kick.appendChild(core.aiLabel('AI picks'));
    var title = body.appendChild(el('h3', 'rec-ci__title', 'Let mediaman get to know you'));
    title.id = 'rec-ci-title';
    body.appendChild(el('p', 'rec-ci__text', 'A few quick cards, about a minute. Your own picks start here, from what you say.'));
    var start = el('button', 'btn btn--lg watch-btn--play rec-ci__start', 'Get started');
    start.type = 'button';
    start.setAttribute('data-taste-checkin', '');
    var acts = body.appendChild(el('div', 'rec-ci__acts'));
    acts.appendChild(start);
    var later = acts.appendChild(el('button', 'btn btn--lg watch-btn--grey', 'Not now'));
    later.type = 'button';
    later.setAttribute('data-taste-later', '');
    return section;
  }

  /* Not now: the server keeps it, so the invitation stays away for a while, and it goes from here. */
  function putAside(button) {
    if (button.getAttribute('aria-disabled') === 'true') return;
    var section = button.closest('.rec-ci');
    button.setAttribute('aria-disabled', 'true');
    MM.api.put(INVITE_URL, { did: 'later' }).then(function () {
      invite = null;
      if (!section || !section.isConnected) return;
      var focused = section.contains(document.activeElement);
      var after = section.nextElementSibling;
      while (after && !after.querySelector('.row-open, .watch-row__title a')) after = after.nextElementSibling;
      function gone() {
        section.remove();
        if (!focused) return;
        var next = after && after.isConnected ? after.querySelector('.row-open, .watch-row__title a') : null;
        if (next) core.focusSoftly(next);
        else if (byId('main-content')) byId('main-content').focus({ preventScroll: true });
      }
      if (core.reduceMotion() || !section.animate) { gone(); return; }
      var fade = section.animate([{ opacity: 1 }, { opacity: 0 }],
        { duration: core.tokenMs('--dur', 200), easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' });
      fade.onfinish = gone;
    }, function (err) {
      button.removeAttribute('aria-disabled');
      if (!loggedOut(err)) core.toast('Couldn’t put this aside. Try again.', { variant: 'error' });
    });
  }

  /* A strip under the row's line: *title* and *text*, a button that opens the check-in, and an X
     that puts the strip aside. */
  function tasteStrip(kind, title, text, go) {
    var strip = el('div', 'rec-strip');
    strip.setAttribute('data-strip', kind);
    var orb = strip.appendChild(el('span', 'ask__orb rec-strip__orb'));
    orb.setAttribute('aria-hidden', 'true');
    orb.appendChild(icon('i-sparkles'));
    var words = strip.appendChild(el('p', 'rec-strip__words'));
    words.appendChild(el('b', null, title));
    words.appendChild(document.createTextNode(' '));
    words.appendChild(el('span', 'rec-strip__text', text));
    var b = strip.appendChild(el('button', 'btn watch-btn--play rec-strip__go', go));
    b.type = 'button';
    b.setAttribute('data-taste-checkin', '');
    var x = strip.appendChild(el('button', 'rec-strip__x'));
    x.type = 'button';
    x.setAttribute('aria-label', 'Not now');
    x.setAttribute('data-strip-x', '');
    x.appendChild(icon('i-xmark'));
    return strip;
  }

  var MOVED_PLAIN = 'See how mediaman sees you now.';
  var movedAt = null; // the made_at of the portrait the moved strip tells of, once read

  function upper(text) { return text.charAt(0).toUpperCase() + text.slice(1); }

  /* What moved in *portrait* since the one before, in a sentence or two: the style that grew the
     most, and one that is new; the one that shrank the most where none grew. */
  function whatMoved(portrait) {
    var lanes = (portrait && portrait.lanes) || [];
    var shift = function (l) { return typeof l.share === 'number' && typeof l.was_share === 'number' ? l.share - l.was_share : 0; };
    var grew = lanes.filter(function (l) { return !l.new && shift(l) > 0; }).sort(function (a, b) { return shift(b) - shift(a); })[0];
    var shrank = lanes.filter(function (l) { return !l.new && shift(l) < 0; }).sort(function (a, b) { return shift(a) - shift(b); })[0];
    var fresh = lanes.filter(function (l) { return l.new; })[0];
    var said = [];
    if (grew) said.push(upper(grew.name) + ' is up to ' + grew.share + '%.');
    if (fresh) said.push(upper(fresh.name) + ' is new.');
    if (!grew && shrank) said.push(upper(shrank.name) + ' is down to ' + shrank.share + '%.');
    return said.length ? said.join(' ') : MOVED_PLAIN;
  }

  function movedStrip() {
    var strip = tasteStrip('moved', 'Your taste moved this week.', MOVED_PLAIN, 'Check in');
    MM.api.get(PORTRAIT_URL).then(function (data) {
      var portrait = data && data.portrait;
      if (!portrait) return;
      movedAt = portrait.made_at || null;
      strip.querySelector('.rec-strip__text').textContent = whatMoved(portrait);
    }, function () { /* it says the portrait moved, and no more */ });
    return strip;
  }

  function dressInvite(section, payload) {
    if (!section || !payload.enabled || !invite || !window.MMTaste) return;
    var line = section.querySelector('.rec-line');
    if (!line) return;
    if (invite.state === 'moved') line.after(movedStrip());
    else if (invite.state === 'unknown') {
      line.after(tasteStrip('learning', 'mediaman is still getting to know you.',
        'A few quick cards, about a minute, and your picks fit better.', 'Get to know you'));
    }
    waitStrips();
  }

  /* The X: the moved portrait is kept as seen, so the strip and the profile's dot stay away; the
     invitation to get to know them is put aside for a while. It goes either way. */
  function putStripAside(x) {
    var strip = x.closest('.rec-strip');
    if (!strip) return;
    var focused = strip.contains(document.activeElement);
    var moved = strip.getAttribute('data-strip') === 'moved';
    strip.remove();
    if (focused) {
      var row = document.querySelector('[data-discover-row="recommended"] .watch-row__scroll');
      if (row) core.focusSoftly(row);
    }
    invite = null;
    if (moved && !movedAt) return;
    var done = moved ? MM.api.put(SEEN_URL, { made_at: movedAt }) : MM.api.put(INVITE_URL, { did: 'later' });
    done.then(function () {
      if (moved) document.dispatchEvent(new CustomEvent('mm:taste-seen', { detail: { state: null } }));
    }, function () { /* it comes back at the next visit */ });
  }

  /* The posters of the trending row, to fan behind the invitation. */
  function fanOf(rows) {
    var found = [];
    rows.forEach(function (r) {
      toArray(r.querySelectorAll('.watch-card__poster > img')).forEach(function (img) {
        var src = img.getAttribute('src');
        if (src && found.indexOf(src) < 0) found.push(src);
      });
    });
    return found;
  }

  /* The Recommended row for *payload*; null when a viewer has it switched off. */
  function recSection(payload, fan) {
    if (!payload.enabled && !isAdmin) return null;
    if (payload.enabled && !(payload.items || []).length && invite && invite.state === 'owed') {
      invite = null;
      rec = null;
      return owedPicks(payload);
    }
    if (payload.enabled && !(payload.items || []).length && invite && invite.state === 'unknown' && window.MMTaste) {
      rec = null;
      return invitation(fan || fanOf(toArray(document.querySelectorAll('[data-discover-row="trending"]'))));
    }
    var section = rowSection('recommended', REC_TITLE);
    if (payload.enabled) section.appendChild(ownLine());
    var body = recBody(payload);
    section.appendChild(body);
    rec = { section: section, body: body, payload: payload };
    if (!payload.enabled) return section;
    ownRefs = ownOf(payload);
    drawOwn();
    dressInvite(section, payload);
    return section;
  }

  function recFailed(err) {
    if (loggedOut(err)) return never();
    rec = null;
    var section = rowSection('recommended', REC_TITLE);
    section.appendChild(failedNote(REC_TITLE, 'recommended'));
    return section;
  }

  function fetchRec(batch, start) {
    return MM.api.get(RECOMMENDED_URL + (batch ? '?batch=' + encodeURIComponent(batch) : '') +
      (start ? '&start=' + encodeURIComponent(start) : ''));
  }

  var visiting = null;

  /* The page's first ask for the picks is the person's visit, which puts another at the top;
     the row and a grid opened as the page loads share it. */
  function visit() {
    if (!visiting) {
      visiting = MM.api.get(RECOMMENDED_URL + '?visit=1');
      visiting.catch(function () { visiting = null; });
    }
    return visiting;
  }

  function loadRecommended() {
    return visit().then(function (payload) { return payload; }, recFailed);
  }

  /* Put a newer answer into the row that is there, without moving it. */
  function updateRec(payload) {
    rec.payload = payload;
    ownRefs = ownOf(payload);
    var body = recBody(payload);
    var old = rec.body;
    rec.body = body;
    drawOwn();
    return swapBody(old, body);
  }

  function retryRec(button) {
    var old = button.closest('[data-discover-row]');
    button.setAttribute('aria-disabled', 'true');
    button.setAttribute('aria-busy', 'true');
    visit().then(function (payload) {
      var section = recSection(payload);
      if (!section) { old.remove(); return; }
      // Read before the swap: a row fading out is inert, so it loses the focus.
      var focused = document.activeElement === button;
      core.swap(old, section);
      startRows(section);
      var focus = section.querySelector('.watch-row__scroll');
      if (focus && focused) core.focusSoftly(focus);
    }, function (err) {
      if (loggedOut(err)) return;
      button.removeAttribute('aria-disabled');
      button.setAttribute('aria-busy', 'false');
      core.toast('Still couldn’t load your picks. Try again in a moment.', { variant: 'error' });
    });
  }

  /* Ask *url* how a refresh goes until take(status) says it is over, or
     lost(message) that nobody can tell. */
  function follow(url, take, lost) {
    var failures = 0;
    function later(ms) { setTimeout(MM.api.poll(tick), ms); }
    function tick() {
      if (document.hidden) { later(POLL_MS); return; }
      MM.api.get(url).then(function (st) {
        failures = 0;
        if (!take(st)) later(POLL_MS);
      }).catch(function (err) {
        if (err && (err.status === 401 || err.status === 403)) { toLogin(); return; }
        failures += 1;
        if (failures >= MAX_FAILURES) {
          lost('Couldn’t reach the server. Check your connection and try again.');
          return;
        }
        later(Math.min(POLL_MS * Math.pow(2, failures), POLL_MAX_MS));
      });
    }
    later(POLL_MS);
  }

  /* ── Landing on Recommended ── */

  /* /recommended sends people here with ?row=recommended: a query, since a
     #fragment of the redirect's own would drop an old #recommendation-<id>.
     The marker leaves the address at once; says whether it was there. */
  function takeLanding() {
    var params = (window.location.search || '').replace(/^\?/, '').split('&').filter(Boolean);
    var rest = params.filter(function (p) { return p !== 'row=recommended'; });
    if (rest.length === params.length) return false;
    address.replace(null, window.location.pathname + (rest.length ? '?' + rest.join('&') : '') + (window.location.hash || ''));
    return true;
  }

  /* Bring the Recommended row up under the top bar, unless there is none
     (picks off) or the person has scrolled while it loaded. */
  function showRecommended() {
    var row = document.querySelector('[data-discover-row="recommended"]');
    if (!row || window.scrollY > 0) return;
    var by = row.getBoundingClientRect().top - core.clearArea().top - 12;
    if (by > 0) window.scrollBy({ top: by, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
  }

  /* ── The slot ── */

  /* Put *content* where the skeleton is: both share one grid cell while the
     skeleton fades out and the rows fade in, so nothing below jumps. */
  function fill(slot, content) {
    slot.removeAttribute('aria-busy');
    var skel = slot.querySelector('.watch-discover-skel');
    function settle() {
      var lefts = content ? toArray(content.querySelectorAll('.watch-row__scroll')).map(function (n) {
        return { node: n, left: n.scrollLeft };
      }) : [];
      address.hold(slot);
      slot.textContent = '';
      if (content) {
        slot.appendChild(content);
        content.classList.remove('is-swapping-in');
        // Moved, they stand at their start.
        lefts.forEach(function (l) { if (l.left) l.node.scrollTo({ left: l.left, behavior: 'instant' }); });
      }
    }
    if (!content || !skel || core.reduceMotion()) {
      settle();
      if (content) startRows(content);
      return;
    }
    var layer = el('div', 'swap-layer watch-discover-layer');
    address.hold(slot);
    skel.replaceWith(layer);
    content.classList.add('is-swapping-in');
    layer.appendChild(content);
    layer.appendChild(skel);
    startRows(content);
    skel.classList.add('swap-out');
    var done = false;
    function finish() { if (!done) { done = true; settle(); } }
    skel.addEventListener('animationend', function (e) { if (e.target === skel) finish(); });
    setTimeout(finish, SWAP_FALLBACK_MS);
  }

  function start(slot, data) {
    isAdmin = !!data.is_admin;
    invite = data.taste_invite || null;
    tmdbOff = data.tmdb_configured === false;
    var discover = data.tmdb_configured ? loadDiscover() : Promise.resolve([]);
    Promise.all([loadRecommended(), discover]).then(function (got) {
      var picks = got[0] && got[0].nodeType ? got[0] : got[0] ? recSection(got[0], fanOf(got[1])) : null;
      var rows = (picks ? [picks] : []).concat(got[1]);
      if (!rows.length) { fill(slot, null); return; }
      var content = el('div', 'watch-discover');
      rows.forEach(function (r) { content.appendChild(r); });
      function show() {
        fill(slot, content);
        if (landing) showRecommended();
      }
      if (watch.detail) watch.detail.underTitle(show);
      else show();
    });
  }

  function pageData() {
    var island = byId('watch-page-data');
    try { return JSON.parse(island ? island.textContent : '{}') || {}; } catch (e) { return {}; }
  }

  document.addEventListener('mm:title-changed', function (e) { updateBadges(e.detail); });

  document.addEventListener('click', function (e) {
    var target = e.target;
    if (!target.closest) return;
    var retry = target.closest('[data-discover-retry]');
    if (retry && retry.getAttribute('aria-disabled') !== 'true') {
      if (retry.getAttribute('data-discover-retry') === 'recommended') retryRec(retry); else retryDiscover(retry);
      return;
    }
    var own = target.closest('[data-own-refresh]');
    if (own) refreshOwn(own);
    var ck = target.closest('[data-taste-checkin]');
    // Recommended's page with no picks offers What you like as the home's row does, not the invitation.
    if (ck) checkIn(ck.closest('.grid-empty') && ck.textContent === WHAT_YOU_LIKE ? 'link' : 'invite');
    var later = target.closest('[data-taste-later]');
    if (later) putAside(later);
    var x = target.closest('[data-strip-x]');
    if (x) putStripAside(x);
  });

  /* The check-in is over: what asked for it goes. */
  document.addEventListener('mm:taste-seen', function () {
    // Where picks from the answers stand stays said until they come.
    if (!invite || invite.state !== 'held') invite = null;
    toArray(document.querySelectorAll('.rec-strip')).forEach(function (n) { n.remove(); });
  });

  /* Answers were saved: picks may follow, so Recommended is read again, now and once more later. */
  var AFTER_ANSWERS_MS = 120000;
  function freshRec() {
    var old = document.querySelector('[data-discover-row="recommended"]');
    if (!old) return;
    visiting = null;
    visit().then(function (payload) {
      if (old.classList.contains('rec-ci') && !(payload.items || []).length && !(invite && invite.state === 'held')) return;
      var section = recSection(payload);
      if (!section || !old.isConnected) return;
      core.swap(old, section);
      startRows(section);
    }, function () { /* it stays as it was */ });
  }

  /* In the invitation's place while the person's first picks are made from their answers. */
  function makingRow() {
    var section = el('section', 'watch-row rec-making');
    section.setAttribute('data-discover-row', 'recommended');
    section.setAttribute('data-row-id', 'recommended');
    var head = section.appendChild(el('div', 'watch-row__head'));
    head.appendChild(el('h2', 'watch-row__title', REC_TITLE));
    var line = section.appendChild(el('p', 'rec-making__line'));
    line.setAttribute('role', 'status');
    var orb = line.appendChild(el('span', 'ask__orb rec-strip__orb'));
    orb.setAttribute('aria-hidden', 'true');
    orb.appendChild(icon('i-sparkles'));
    line.appendChild(el('span', null, 'Making your picks. It can take a minute or two.'));
    var viewport = section.appendChild(el('div', 'watch-row__viewport'));
    viewport.setAttribute('aria-hidden', 'true');
    var row = viewport.appendChild(el('div', 'watch-row__scroll'));
    for (var i = 0; i < 10; i++) {
      var skel = row.appendChild(el('div', 'watch-card--skel'));
      skel.appendChild(el('span', 'skel skel--poster'));
      skel.appendChild(el('span', 'skel skel--line'));
    }
    return section;
  }

  /* Picks owed from answers given while a hold stood, which has passed: made now from those
     answers, the row showing them being made; held again, the row says until when. */
  function owedPicks(payload) {
    var row = makingRow();
    function back() {
      var section = recSection(payload);
      if (!row.isConnected) return;
      if (!section) { row.remove(); return; }
      core.swap(row, section);
      startRows(section);
    }
    MM.api.post(OWED_URL, {}).then(function (r) {
      if (r && r.picks) { awaitPicks(0); return; }
      if (r && r.held) invite = { state: 'held', held: r.held };
      back();
    }, function (err) {
      if (!loggedOut(err)) back();
    });
    return row;
  }

  // Soon, then less often: picks take a minute or two to make, and the last ask is ~6 minutes on.
  var MAKING_WAITS = [4000, 8000, 15000, 30000, 60000, 60000, 60000, 60000, 60000];

  /* Ask for the picks being made until they come, at MAKING_WAITS; at the last, the row as it is. */
  function awaitPicks(at) {
    setTimeout(MM.api.poll(function () {
      var row = document.querySelector('.rec-making');
      if (!row) return;
      var last = at + 1 >= MAKING_WAITS.length;
      fetchRec(null).then(function (payload) {
        if (!(payload.items || []).length && !last) { awaitPicks(at + 1); return; }
        var section = recSection(payload);
        if (!row.isConnected) return;
        if (!section) { row.remove(); return; }
        core.swap(row, section);
        startRows(section);
      }, function (err) {
        if (loggedOut(err)) return;
        if (!last) awaitPicks(at + 1);
      });
    }), MAKING_WAITS[at]);
  }

  document.addEventListener('mm:taste-changed', function (e) {
    if (invite && invite.state === 'unknown') invite = { state: null };
    // Answered, the invitation and the strip are done with; held, the row says where picks stand.
    if (e.detail && e.detail.held) invite = { state: 'held', held: e.detail.held };
    else if (e.detail && e.detail.answered) invite = { state: null };
    var picks = !!(e.detail && e.detail.picks);
    var ci = document.querySelector('.rec-ci');
    if (picks && ci) {
      core.swap(ci, makingRow());
      awaitPicks(0);
      return;
    }
    if (document.querySelector('.rec-making')) return;
    freshRec();
    if (picks) setTimeout(freshRec, AFTER_ANSWERS_MS);
  });

  watch.browse = { card: card };

  var landing = takeLanding();
  var slot = byId('watch-discover-slot');
  function startSlot() { start(slot, pageData()); }
  // Behind the pane or title the page was opened at, its rows wait for that one's files (watch/behind.js).
  if (slot && slot.closest('.is-behind')) document.addEventListener('mm:home-shown', startSlot, { once: true });
  else if (slot) startSlot();
  startLibrary();
})();
