/* Watch page: the person's AI picks and trending, which Watch next shows; in its heading See all,
 * What you like and each person's Refresh of their own picks, and under it what the line says; the
 * invitation to check in for someone mediaman does not know yet, and a word when their taste has
 * moved; the badges on the posters; the rest of the library rows as they are scrolled; and what
 * the picks, trending and those rows hold when opened as a grid.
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
  var pageData = core.pageData;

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
  var SETTINGS_HREF = '/settings/ai';
  var NO_KEY = 'New ones need an OpenAI key, set in Settings.';
  var NO_CLAUDE_KEY = 'New ones need a Claude key, set in Settings.';
  var NO_TMDB = 'Connect TMDB in Settings to get picks.';
  var OFF = 'AI isn’t available right now.';
  var PICKS_MOST = 100; // the newest picks the grid shows, as the server does
  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$|^(rec|pick)-[0-9]{1,10}$/;
  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var GRID_PAGE = 60;
  var DAY_MS = 86400000;
  var POLL_MS = 3000;
  var POLL_MAX_MS = 30000;
  var MAX_FAILURES = 8;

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
    var badge = core.stateBadge(item.download_state, item.download_pct, item.in_library, item.download_says);
    if (badge) poster.appendChild(badge);
    // A pick made since the person's visit before.
    if (item.new && item.ai_pick) poster.appendChild(el('span', 'watch-badge rec-new', 'New'));
    link.appendChild(poster);
    var kind = item.kind === 'movie' ? 'Movie' : 'TV';
    var sub = el('span', 'watch-card__sub', typeof item.year === 'number' ? kind + ' · ' + item.year : kind);
    core.cardWords(article, link, item, item.ai_pick ? pickCaption(sub) : sub);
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

  function cardsOf(items) {
    return (items || []).map(card).filter(Boolean);
  }

  /* ── Trending ── */

  var TRENDING = 'trending';

  function ofKind(cards, kind) {
    if (kind !== 'movie' && kind !== 'tv') return cards;
    return cards.filter(function (c) {
      return (c.querySelector('.watch-card__link').getAttribute('data-kind') === 'movie') === (kind === 'movie');
    });
  }

  var asking = null;

  /* Asked for once for Watch next and a grid opened before it is here. */
  function discover() {
    if (!asking) {
      asking = MM.api.get(DISCOVER_URL);
      var done = function () { asking = null; };
      asking.then(done, done);
    }
    return asking;
  }

  /* The trending titles of a discover answer, and where they go on. */
  function trendingOf(data) {
    var row = (data.rows || []).filter(function (r) { return r.id === TRENDING; })[0];
    return { items: row ? row.items : [], next: row ? row.next_page : null };
  }

  /* The later pages of trending. */
  function discoverPage(page) {
    return MM.api.get(DISCOVER_URL + '?row=' + TRENDING + '&page=' + page).then(function (data) {
      return { items: data.items || [], next: data.next_page };
    });
  }

  /* The grid of trending; of one kind ("movie" or "tv") when given. */
  function discoverGrid(at) {
    function from(kind) {
      // '': asked for at once, with placeholders in its place (grid.js).
      return { cards: [], next: '', fetchPage: function (page) {
        var got = page === '' ? discover().then(trendingOf) : discoverPage(page);
        return got.then(function (answer) { return { cards: ofKind(cardsOf(answer.items), kind), next: answer.next }; });
      } };
    }
    var made = from(at.sort);
    made.sort = { label: 'Show', choose: function (kind) { return from(kind); } };
    return made;
  }

  /* ── Your library ── */

  /* The rest of a library row, past the cards the page came with. *more*: the
     order and the size of a grid's page. */
  function libraryPages(kind, more) {
    return function (after) {
      var query = typeof more === 'function' ? more() : more || '';
      return MM.api.get(LIBRARY_URL + kind + '/row?after=' + encodeURIComponent(after) + query).then(function (data) {
        return { cards: (data.items || []).map(watch.search.card), next: data.next, total: data.total };
      });
    };
  }

  function startLibrary() {
    toArray(document.querySelectorAll('.watch-row__viewport[data-row-next]')).forEach(function (viewport) {
      var kind = viewport.getAttribute('data-row-kind');
      watch.rowsLoad.start(viewport, {
        title: viewport.querySelector('.watch-row__scroll').getAttribute('aria-label'),
        next: viewport.getAttribute('data-row-next'),
        // New in the library's row leaves out what stands above it on the home; its grid holds all.
        fetchPage: libraryPages(kind, kind === 'recent' ? function () { return '&home=1' + core.atTop(); } : '')
      });
    });
  }

  var AHEAD_MS = 30000;
  // New in the library's first page, read as its See all is about to be pressed, so that the
  // row's cards can travel into the grid: { when, page: once it has come }.
  var ahead = null;

  function readAhead(e) {
    var see = e.target.closest && e.target.closest('[data-row-open="recent"]');
    if (!see || !see.hasAttribute('href') || (ahead && Date.now() - ahead.when < AHEAD_MS)) return;
    var read = ahead = { when: Date.now(), page: null };
    libraryPages('recent', '&limit=' + GRID_PAGE)('').then(function (page) { read.page = page; }, function () {
      if (ahead === read) ahead = null;
    });
  }

  ['pointerover', 'pointerdown', 'focusin'].forEach(function (type) { document.addEventListener(type, readAhead); });

  /* A title changed, or a press elsewhere may have changed one: what was read is out of date. */
  function forgetAhead(e) {
    if (e.type !== 'click' || !(e.target.closest && e.target.closest('[data-row-open="recent"]'))) ahead = null;
  }

  document.addEventListener('click', forgetAhead, true);
  document.addEventListener('mm:title-changed', forgetAhead);

  /* A library row's grid: newest first, from its own first page, as the row leaves some out. */
  function libraryGrid(at) {
    function pages(sort) {
      var read = libraryPages(at.id, '&limit=' + GRID_PAGE + (sort === 'added' ? '' : '&sort=' + sort));
      return function (after) {
        return read(after).then(function (page) {
          // Titles may have come since the row, whose number the grid opened with, was counted.
          if (!after) page.placed = function () { watch.grid.recount(at.id, page.total); };
          return page;
        });
      };
    }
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
    var page = at.id === 'recent' && at.sort === 'added' && ahead && Date.now() - ahead.when < AHEAD_MS ? ahead.page : null;
    ahead = null;
    if (at.drawn) made.next = at.drawn.next;
    else Object.assign(made, page || { cards: [], next: '' });
    return made;
  }

  watch.expand.source('recent', libraryGrid);
  watch.expand.source(TRENDING, discoverGrid);

  /* ── AI picks ── */

  var isAdmin = false;
  var tmdbOff = false;
  var rec = null; // { payload }, the picks as last read
  var older = null; // reads the batches older than the picks', once asked
  var chosen = 'all'; // what Watch next shows
  var firstMaking = false; // the person's first picks are being made from their answers
  var next = byId('watch-next');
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

  function part(selector) { return next && next.querySelector(selector); }

  function ownButton() { return part('[data-own-refresh]'); }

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

  /* The batches older than the one *payload* starts at. */
  function olderPicks(payload) {
    var ids = payload.batches.map(function (b) { return b.id; });
    var start = payload.batch;
    function gone(err) { if (!err || err.status !== 404) throw err; }
    function page(older) { return { items: older.items || [], next: older.next_batch }; }
    function skip(batch) {
      var after = ids.indexOf(batch) + 1;
      return after && after < ids.length ? load(ids[after]) : { items: [], next: null };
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
     newest first or A to Z; no more than the server's newest hundred. Another order puts in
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
      var newest = cards.slice().sort(function (a, b) { return a.getAttribute('data-order') - b.getAttribute('data-order'); });
      return sort === 'best' ? byFit(newest) : newest;
    }
    /* Best for you: by the rank the server gives each pick, those without one after, as they come. */
    function byFit(cards) {
      return cards.map(function (c, i) {
        var fit = Number(c.getAttribute('data-fit'));
        return { card: c, fit: fit > 0 ? fit : Infinity, i: i };
      }).sort(function (a, b) { return (a.fit === b.fit ? 0 : a.fit - b.fit) || a.i - b.i; }).map(function (x) { return x.card; });
    }
    function page(load) {
      if (!asked) asked = load().catch(function (err) { asked = null; throw err; });
      return asked;
    }
    function make(load, cards, next, top) {
      return { cards: cards, next: next, empty: empty, lead: top,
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

  /* The room held as tall as the row will be, and the row after it: its cards, as many as fit at
     --top-w, share the width, so are taller than --top-w says. */
  function hold(room) {
    if (!window.ResizeObserver) return;
    var probe = room.appendChild(el('div', 'rec-top-probe'));
    probe.setAttribute('aria-hidden', 'true');
    new window.ResizeObserver(function () {
      var width = room.clientWidth;
      var base = probe.getBoundingClientRect().width;
      if (!(width > 0 && base > 0)) return;
      var fit = Math.max(1, Math.floor((width + TOP_GAP + 0.5) / (base + TOP_GAP)));
      room.style.setProperty('--top-card-w', Math.min((width + TOP_GAP) / fit - TOP_GAP, base * 1.5) + 'px');
    }).observe(room);
  }

  /* Over the top picks: that they are the person's alone, how many are new, and the way to What
     you like, which shapes them. */
  function intro() {
    var line = el('p', 'rec-intro');
    line.appendChild(core.aiLabel('Only you see these'));
    line.appendChild(el('span', 'rec-intro__text'));
    if (window.MMTaste) {
      var taste = line.appendChild(el('button', 'rec-intro__taste'));
      taste.type = 'button';
      taste.appendChild(el('span', null, 'What you like'));
      taste.appendChild(icon('i-chevron-right'));
      taste.addEventListener('click', function () {
        window.MMTaste.openCheckin({ from: 'link', opener: taste });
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


  /* While picks are made the line's words are for a screen reader alone, and others change beside
     them; new picks end these with a word of their own. */
  function drawMaking(line, said, busy) {
    function hide() {
      making.stop();
      making.node.remove();
      making = null;
      said.classList.remove('sr-only');
      markWorking(line, !!rec.payload.taste_updating);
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
    var hold = !!rec && rec.payload.taste_updating === true;
    toArray(next.querySelectorAll('.rec-strip')).forEach(function (n) { n.hidden = hold; });
  }

  /* Under another choice than AI picks the line says only what a person must know or act on. */
  function mustKnow(payload, state) {
    var mine = payload.my_refresh;
    if (state === 'busy' || payload.taste_updating || mine.reason === 'unavailable' || mine.reason === 'paused' ||
      (mine.reason === 'not_configured' && isAdmin) || ownFailed) return ownText(payload, state);
    return mine.reason === 'off' ? 'New picks on request are turned off.' : '';
  }

  /* An admin's line while recommendations are switched off; a viewer is told nothing. */
  function sayOff(said) {
    if (!isAdmin || said.firstChild) return;
    said.appendChild(document.createTextNode('Recommendations are switched off. '));
    var link = el('a', 'watch-row__link', 'Turn them on in Settings');
    link.setAttribute('href', SETTINGS_HREF);
    said.appendChild(link);
  }

  /* The AI's chip, whose sparkle twinkles, before the line's words while the AI is at work. */
  function markWorking(line, on) {
    var chip = line.querySelector('.ai-label');
    if (on && !chip) line.insertBefore(core.aiLabel('AI picks'), line.querySelector('.rec-line__text'));
    else if (!on && chip) chip.remove();
  }

  /* The line under Watch next's heading and the person's own Refresh in it. */
  function drawOwn() {
    var line = part('.rec-line');
    if (!line) return;
    var said = line.querySelector('.rec-line__text');
    if (rec && !rec.payload.enabled) {
      sayOff(said);
      return;
    }
    var state = rec ? ownState(rec.payload.my_refresh) : 'none';
    if (firstMaking) state = 'none';
    var says = firstMaking ? MAKING_FIRST : !rec ? '' : (chosen === 'ai' ? ownText : mustKnow)(rec.payload, state);
    var button = ownButton();
    if (said.textContent !== says) {
      // The toast tells of new picks.
      if (state !== 'busy' && making && ownFresh) said.setAttribute('aria-live', 'off');
      else said.removeAttribute('aria-live');
      said.textContent = says;
    }
    if (rec) {
      var working = firstMaking || state === 'busy' || rec.payload.taste_updating === true;
      drawMaking(line, said, state === 'busy');
      line.classList.toggle('is-taste', state !== 'busy' && rec.payload.taste_updating === true);
      markWorking(line, working || !!making);
      if (rec.payload.taste_updating === true) followTaste();
      waitStrips();
    }
    if (watch.next) watch.next.bare();
    if (state === 'none') {
      var focused = button && document.activeElement === button;
      if (button) button.remove();
      var pill = focused && part('.fpill.on');
      if (pill) core.focusSoftly(pill);
      return;
    }
    if (!button) part('.wn__tools').appendChild(refreshButton());
    setRefresh(state);
    if (!ownBusy && rec.payload.my_refresh.running) followOwn(false);
  }

  /* See all: the whole of the picks, or of trending, while that is chosen. */
  function drawSee() {
    var see = part('.wn__see');
    if (!see) return;
    var total = rec && rec.payload.total;
    var id = chosen === 'ai' && total > 0 ? 'recommended' : chosen === TRENDING ? TRENDING : '';
    see.hidden = !id;
    if (!id) {
      see.removeAttribute('href');
      see.removeAttribute('data-row-open');
      return;
    }
    see.setAttribute('href', '/?all=' + id);
    see.setAttribute('data-row-open', id);
    see.querySelector('span').textContent = id === 'recommended' ? 'Best fits and all ' + total + ' picks' : 'See all';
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

  /* With the button pressed, which gets the keyboard back: Safari gives a pressed one no focus. */
  function checkIn(from, opener) { if (window.MMTaste) window.MMTaste.openCheckin({ from: from, opener: opener }); }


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

  /* For someone mediaman does not know yet and who has no picks: the invitation, over the titles.
     A few of this week's trending posters are fanned behind it once they are in. */
  function invitation() {
    var group = el('div', 'rec-ci');
    group.setAttribute('role', 'group');
    group.setAttribute('aria-labelledby', 'rec-ci-title');
    var box = group.appendChild(el('div', 'rec-ci__box'));
    var pics = box.appendChild(el('div', 'rec-ci__fan'));
    pics.setAttribute('aria-hidden', 'true');
    if (!tmdbOff) discover().then(function (data) { fan(pics, trendingOf(data).items); }, function () { /* no fan */ });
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
    return group;
  }

  function fan(pics, items) {
    (items || []).map(function (item) { return safePath(item.poster_url); }).filter(Boolean).slice(0, 3).forEach(function (src) {
      var img = el('img');
      img.setAttribute('src', src);
      img.setAttribute('alt', '');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      pics.appendChild(el('span')).appendChild(img);
    });
  }

  /* What asks for the check-in, between the line and the titles: the invitation for someone with
     no picks, or a strip over those they have. */
  function dress() {
    var slot = part('.wn__invite');
    if (!slot || !rec) return;
    var kind = '';
    if (rec.payload.enabled && !firstMaking && invite && window.MMTaste) {
      if (invite.state === 'moved') kind = 'moved';
      else if (invite.state === 'unknown') kind = (rec.payload.items || []).length ? 'learning' : 'invite';
    }
    if ((slot.getAttribute('data-kind') || '') !== kind) {
      slot.textContent = '';
      slot.setAttribute('data-kind', kind);
      if (kind === 'invite') slot.appendChild(invitation());
      else if (kind === 'moved') slot.appendChild(movedStrip());
      else if (kind === 'learning') {
        slot.appendChild(tasteStrip('learning', 'mediaman is still getting to know you.',
          'A few quick cards, about a minute, and your picks fit better.', 'Get to know you'));
      }
    }
    waitStrips();
  }

  function emptySlot() {
    var slot = part('.wn__invite');
    if (!slot) return;
    slot.textContent = '';
    slot.removeAttribute('data-kind');
  }

  /* Where the focus goes when what had it has gone: the first title, or the chosen filter. */
  function focusTitles() {
    var to = part('.watch-grid .watch-card__link') || part('.fpill.on');
    if (to) core.focusSoftly(to);
    else if (byId('main-content')) byId('main-content').focus({ preventScroll: true });
  }

  /* Not now: the server keeps it, so the invitation stays away for a while, and it goes from here. */
  function putAside(button) {
    if (button.getAttribute('aria-disabled') === 'true') return;
    var group = button.closest('.rec-ci');
    button.setAttribute('aria-disabled', 'true');
    MM.api.put(INVITE_URL, { did: 'later' }).then(function () {
      invite = null;
      if (!group || !group.isConnected) return;
      var focused = group.contains(document.activeElement);
      function gone() {
        emptySlot();
        if (watch.next) {
          watch.next.bare();
          // With the invitation gone, AI picks says there are none.
          if (!refsOf(rec.payload)) watch.next.picksChanged();
        }
        if (focused) focusTitles();
      }
      if (core.reduceMotion() || !group.animate) { gone(); return; }
      var fade = group.animate([{ opacity: 1 }, { opacity: 0 }],
        { duration: core.tokenMs('--dur', 200), easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' });
      fade.onfinish = gone;
    }, function (err) {
      button.removeAttribute('aria-disabled');
      if (!loggedOut(err)) core.toast('Couldn’t put this aside. Try again.', { variant: 'error' });
    });
  }

  /* The X: the moved portrait is kept as seen, so the strip and the profile's dot stay away; the
     invitation to get to know them is put aside for a while. It goes either way. */
  function putStripAside(x) {
    var strip = x.closest('.rec-strip');
    if (!strip) return;
    var focused = strip.contains(document.activeElement);
    var moved = strip.getAttribute('data-strip') === 'moved';
    strip.remove();
    if (focused) focusTitles();
    invite = null;
    if (moved && !movedAt) return;
    var done = moved ? MM.api.put(SEEN_URL, { made_at: movedAt }) : MM.api.put(INVITE_URL, { did: 'later' });
    done.then(function () {
      if (moved) document.dispatchEvent(new CustomEvent('mm:taste-seen', { detail: { state: null } }));
    }, function () { /* it comes back at the next visit */ });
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

  /* ── The picks, and what Watch next asks of this ── */

  function fetchRec(batch, start) {
    return MM.api.get(RECOMMENDED_URL + (batch ? '?batch=' + encodeURIComponent(batch) : '') +
      (start ? '&start=' + encodeURIComponent(start) : ''));
  }

  var visiting = null;

  /* The page's first ask for the picks is the person's visit, which puts another at the top; Watch
     next and a grid opened as the page loads share it. A failure is asked again. */
  function visit() {
    if (!visiting) {
      visiting = MM.api.get(RECOMMENDED_URL + '?visit=1').then(function (payload) {
        takeRec(payload);
        return payload;
      });
      visiting.catch(function (err) {
        visiting = null;
        loggedOut(err);
      });
    }
    return visiting;
  }

  function takeRec(payload) {
    rec = { payload: payload };
    older = null;
    ownRefs = ownOf(payload);
    if (payload.enabled && !(payload.items || []).length && invite && invite.state === 'owed') {
      invite = null;
      owedPicks(payload);
    }
    dress();
    drawOwn();
    drawSee();
  }

  /* A newer answer: the line, the heading and, under AI picks, the titles follow it. */
  function updateRec(payload) {
    takeRec(payload);
    visiting = Promise.resolve(payload);
    if (watch.next) watch.next.picksChanged();
  }

  var AI_REASON = { kind: 'ai', text: 'AI pick', short: 'AI pick' };
  var TRENDING_REASON = { kind: 'trending', text: 'Trending this week', short: 'Trending', why: 'One of the most watched titles on TMDB this week.' };

  function because(items, reason) {
    return (items || []).map(function (item) { return Object.assign({}, item, { reason: reason }); });
  }

  /* A page of AI picks for Watch next: the latest, best fit first, then from *cursor* the older batches. */
  function pickPage(cursor) {
    return visit().then(function () {
      if (!older) older = olderPicks(rec.payload);
      if (!cursor) return { items: byFit(rec.payload.items || []), next: rec.payload.next_batch };
      return older(cursor);
    }).then(function (page) {
      return { items: because(page.items, AI_REASON), cursor: page.next || null, end: !page.next };
    });
  }

  function trendingPage(cursor) {
    var got = cursor ? discoverPage(cursor) : discover().then(trendingOf);
    return got.then(function (answer) {
      return { items: because(answer.items, TRENDING_REASON), cursor: answer.next ? String(answer.next) : null, end: !answer.next };
    });
  }

  /* What stands in the titles' place under AI picks with none; null while something else says it. */
  function noPicksNote() {
    if (!rec || !rec.payload.enabled || firstMaking || part('.rec-ci') || (rec.payload.items || []).length) return null;
    var none = noPicks(rec.payload);
    var note = el('p', 'watch-row__note');
    note.setAttribute('data-no-picks', '');
    note.appendChild(el('span', null, 'No picks yet. ' + none.text));
    if (none.checkin) {
      var go = note.appendChild(el('button', 'watch-row__retry', 'Get to know you'));
      go.type = 'button';
      go.setAttribute('data-taste-checkin', '');
    }
    return note;
  }

  /* Whether nothing stands over the titles. */
  function quiet() {
    var slot = part('.wn__invite');
    var line = part('.rec-line__text');
    return !(slot && slot.children.length) && !(line && line.textContent);
  }

  /* ── Landing on AI picks ── */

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

  /* Bring Watch next up under the top bar, unless the person has scrolled while it loaded. */
  function showNext() {
    if (window.scrollY > 0) return;
    var by = next.getBoundingClientRect().top - core.clearArea().top - 12;
    if (by > 0) window.scrollBy({ top: by, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
  }

  function addTaste() {
    var button = el('button', 'wn__act wn__taste');
    button.type = 'button';
    button.setAttribute('data-wn-taste', '');
    button.appendChild(icon('i-sliders', 'wn__taste-ico'));
    button.appendChild(el('span', 'wn__taste-word', 'What you like'));
    button.appendChild(icon('i-chevron-right', 'wn__taste-chev'));
    part('.wn__tools').appendChild(button);
  }

  function start() {
    var data = pageData();
    isAdmin = !!data.is_admin;
    invite = data.taste_invite || null;
    tmdbOff = data.tmdb_configured === false;
    var ai = !!part('[data-wn-filter="ai"]');
    if (ai && window.MMTaste) addTaste();
    visit().then(function () { if (landing && ai) showNext(); }, function () { /* AI picks offers Try again */ });
  }

  document.addEventListener('mm:title-changed', function (e) { updateBadges(e.detail); });

  document.addEventListener('click', function (e) {
    var target = e.target;
    if (!target.closest) return;
    var own = target.closest('[data-own-refresh]');
    if (own) refreshOwn(own);
    var ck = target.closest('[data-taste-checkin]');
    // Recommended's page with no picks offers What you like, not the invitation.
    if (ck) checkIn(ck.closest('.grid-empty') && ck.textContent === WHAT_YOU_LIKE ? 'link' : 'invite', ck);
    var mine = target.closest('[data-wn-taste]');
    if (mine) checkIn('link', mine);
    var later = target.closest('[data-taste-later]');
    if (later) putAside(later);
    var x = target.closest('[data-strip-x]');
    if (x) putStripAside(x);
  });

  /* The check-in is over: what asked for it goes. */
  document.addEventListener('mm:taste-seen', function () {
    // Where picks from the answers stand stays said until they come.
    if (!invite || invite.state !== 'held') invite = null;
    if (next) toArray(next.querySelectorAll('.rec-strip')).forEach(function (n) { n.remove(); });
  });

  /* Answers were saved: picks may follow, so they are read again, now and once more later. */
  var AFTER_ANSWERS_MS = 120000;
  function freshRec() {
    if (!rec || firstMaking) return;
    var had = refsOf(rec.payload);
    visiting = null;
    visit().then(function (payload) {
      // With no picks, what stands in their place may still have changed.
      if (watch.next && (!had || refsOf(payload) !== had)) watch.next.picksChanged();
    }, function () { /* they stay as they were */ });
  }

  function refsOf(payload) {
    return (payload.items || []).map(function (i) { return i.ref; }).join(' ');
  }

  var MAKING_FIRST = 'Making your picks. It can take a minute or two.';

  /* Picks owed from answers given while a hold stood, which has passed: made now from those
     answers, the line saying so; held again, it says until when. */
  function owedPicks(payload) {
    firstMaking = true;
    function back() {
      firstMaking = false;
      updateRec(payload);
    }
    MM.api.post(OWED_URL, {}).then(function (r) {
      if (r && r.picks) { awaitPicks(0); return; }
      if (r && r.held) invite = { state: 'held', held: r.held };
      back();
    }, function (err) {
      if (!loggedOut(err)) back();
    });
  }

  // Soon, then less often: picks take a minute or two to make, and the last ask is ~6 minutes on.
  var MAKING_WAITS = [4000, 8000, 15000, 30000, 60000, 60000, 60000, 60000, 60000];

  /* Ask for the picks being made until they come, at MAKING_WAITS; at the last, as they are. */
  function awaitPicks(at) {
    setTimeout(MM.api.poll(function () {
      if (!firstMaking) return;
      var last = at + 1 >= MAKING_WAITS.length;
      fetchRec(null).then(function (payload) {
        if (!(payload.items || []).length && !last) { awaitPicks(at + 1); return; }
        firstMaking = false;
        updateRec(payload);
      }, function (err) {
        if (loggedOut(err)) return;
        if (!last) { awaitPicks(at + 1); return; }
        firstMaking = false;
        drawOwn();
      });
    }), MAKING_WAITS[at]);
  }

  document.addEventListener('mm:taste-changed', function (e) {
    if (invite && invite.state === 'unknown') invite = { state: null };
    // Answered, the invitation and the strip are done with; held, AI picks says where picks stand.
    if (e.detail && e.detail.held) invite = { state: 'held', held: e.detail.held };
    else if (e.detail && e.detail.answered) invite = { state: null };
    var picks = !!(e.detail && e.detail.picks);
    if (picks && part('.rec-ci')) {
      firstMaking = true;
      emptySlot();
      drawOwn();
      awaitPicks(0);
      return;
    }
    if (firstMaking) return;
    freshRec();
    if (picks) setTimeout(freshRec, AFTER_ANSWERS_MS);
  });

  var landing = takeLanding();
  watch.browse = {
    card: card,
    pages: { ai: pickPage, trending: trendingPage },
    chosen: function (filter) { chosen = filter; drawOwn(); drawSee(); },
    noPicks: noPicksNote,
    quiet: quiet,
    landing: landing
  };

  var page = byId('watch-page');
  // Behind the pane or title the page was opened at, this waits for that one's files (watch/behind.js).
  if (page && page.classList.contains('is-behind')) document.addEventListener('mm:home-shown', start, { once: true });
  else start();
  startLibrary();
})();
