/* Watch: the search bar, its sheet of categories, the suggestions and the
 * results, in two groups: titles in the library, then titles from TMDB that are
 * not. Cards built here mirror templates/_watch_card.html. Nothing is built with
 * innerHTML: titles come from Plex and TMDB. A category's or person's page
 * (watch/explore.js) stands in the results' place, on MMWatch.search.stage. Where there is an AI, the sheet opens
 * on Tonight and the person's own phrases, and a sentence can be asked (watch/ask.js,
 * watch/tonight.js); the search itself never waits for it.
 * Needs watch/core.js and watch/address.js; watch/explore.js when
 * it starts.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;
  var byId = core.byId;
  var el = core.el;
  var safePath = core.safePath;

  var SEARCH_URL = '/api/watch/search?q=';
  var TMDB_URL = '/api/watch/search/tmdb?q=';
  var SEARCH_DELAY_MS = 200;
  var COMPOSING_MS = 400;
  var EXAMPLE_MS = 3200;
  // The field's words change: eased out, the old ones are under a twentieth by halfway, and the
  // new ones start there, so the two are never drawn together and the field is never empty for long.
  var HINT_OUT_MS = 120;
  var HINT_IN_DELAY_MS = 60;
  var STEP_MS = 10000; // a step back this late was never made: a Back after it is the person's
  var SKELETONS = 6;
  var LIB_WAIT_MS = 1000; // the longest they wait for the library, which heads them
  var GUESS_MS = 500; // a pause in the typing after nothing was found, before a guess is asked for
  var TOGETHER_MS = 300; // the longest the library's answer, over results on the page, waits for TMDB's
  // The categories that lead the sheet's list, in the usual order.
  var FIRST = ['action', 'comedy', 'thriller', 'science-fiction', 'drama', 'horror', 'family', 'crime', 'romance', 'fantasy', 'animation', 'documentary'];
  var CATEGORY_SPOTS = 24; // held for the categories on their way
  var PEOPLE = 6;
  var NO_PEOPLE = 'mm.watch.no-people'; // stored while none of the library are known, so no place is held for them
  var SEARCH_FAILED = 'Couldn’t search just now.';
  var TMDB_FAILED = 'Couldn’t search for titles outside the library just now.';
  var CATEGORIES_FAILED = 'Couldn’t load the categories just now.';
  var LABEL = 'Search films and shows';
  var SHORT_LABEL = 'Search';
  var ASK_HINT = 'Search, or just ask';
  var EXAMPLES = ['popular action movies', 'an actor’s name', 'comedies to watch tonight', 'something scary'];
  var TRIES = ['popular action movies', 'popular comedy movies', 'top rated sci-fi'];
  var NO_TITLE = 'no-title'; // the line under people who were found alone
  var NOTHING = 'nothing-'; // what stands where nothing was found at all
  var TRIES_EMPTY = ['popular action movies', 'popular comedy movies', 'something scary'];
  var LENS = 'M10.5 4a6.5 6.5 0 100 13 6.5 6.5 0 000-13M15.5 15.5L20 20';
  var PAGE_PARAMS = { genre: null, type: null, sort: null, where: null, decade: null, person: null, all: null, like: null };
  var LIKE_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$/;

  var dur = window.MM.dom.minutes;

  /* A library title's card; its link carries the ref: it is what takes focus
     back when the detail closes. */
  function libraryCard(item) {
    var card = el('article', 'watch-card');
    var link = el('a', 'watch-card__link');
    var at = /^\/watch\/(movie|show)\/([0-9]+)(\?|$)/.exec(item.href || '');
    var ref = item.ref || (at ? at[1] + '-' + at[2] : '');
    if (ref) link.setAttribute('data-title-ref', ref);
    link.href = safePath(item.href) || '/';
    var poster = core.posterBox(item);
    var posterUrl = safePath(item.poster_url);
    if (posterUrl) {
      var img = el('img');
      core.cardPoster(img, posterUrl);
      img.alt = '';
      img.loading = 'lazy';
      img.decoding = 'async';
      img.setAttribute('data-broken-on-error', '');
      poster.appendChild(img);
    }
    // One on its way back from an eviction says how its download stands, as any download's card does.
    if (/^(queued|downloading|waiting_for_space)$/.test(item.download_state || '')) {
      poster.appendChild(core.stateBadge(item.download_state, item.download_pct, false, item.download_says));
    }
    if (item.progress_pct) {
      var bar = el('progress', 'watch-bar');
      bar.max = 100;
      bar.value = item.progress_pct;
      bar.setAttribute('aria-hidden', 'true');
      poster.appendChild(bar);
    }
    link.appendChild(poster);

    var sub = item.subtitle || '';
    if (item.minutes_left && !/ left$/.test(sub)) {
      sub += ' · ' + dur(item.minutes_left) + ' left';
    }
    core.cardWords(card, link, item, core.caption(el('span', 'watch-card__sub'), sub));
    sayApart(link, item);
    card.appendChild(link);
    core.addMarks(card, poster, item);
    return card;
  }

  /* One Watch cannot open, which only an admin finds: its menu has what can be done of it. */
  function buildUnheldCard(item) {
    var card = libraryCard(item);
    var link = card.querySelector('.watch-card__link');
    link.removeAttribute('href');
    link.tabIndex = 0;
    card.setAttribute('data-key', item.key);
    card.setAttribute('data-admin', JSON.stringify(item.admin));
    core.addMore(card, item.title);
    return card;
  }

  /* A title TMDB knows, in the library or not; *plain*: its heading says which. */
  function buildTmdbCard(item, plain) {
    var card = el('article', 'watch-card');
    var link = el('a', 'watch-card__link');
    link.setAttribute('data-title-ref', item.ref || '');
    if (item.kind === 'movie' || item.kind === 'show') link.setAttribute('data-kind', item.kind);
    if (item.in_library) link.setAttribute('data-in-library', '');
    link.href = safePath(item.href) || '#title=' + encodeURIComponent(item.ref || '');
    var poster = core.posterBox(item);
    var posterUrl = safePath(item.poster_url);
    if (posterUrl) {
      var img = el('img');
      core.cardPoster(img, posterUrl);
      img.alt = '';
      img.loading = 'lazy';
      img.decoding = 'async';
      img.setAttribute('data-broken-on-error', '');
      poster.appendChild(img);
    }
    var badge = plain ? null : core.stateBadge(item.download_state, item.download_pct, item.in_library, item.download_says);
    if (badge) poster.appendChild(badge);
    link.appendChild(poster);
    core.cardWords(card, link, item, el('span', 'watch-card__sub', kindLine(item)));
    sayApart(link, item);
    card.appendChild(link);
    core.addMarks(card, poster, item);
    return card;
  }

  /* Whether there is nothing to download of it, though Plex may not have it yet. */
  function isHeld(item) { return !!item.in_library || /^(in_library|partial)$/.test(item.download_state || ''); }

  function kindLine(item) {
    return (item.kind === 'show' ? 'TV' : 'Movie') + (item.year ? ' · ' + item.year : '');
  }

  /* For a screen reader alone, after a title and its line: what sayApart's *item* has that another
     of the same words lacks (toldApart). */
  function sayApart(node, item) {
    if (item.apart) node.appendChild(el('span', 'sr-only', ', ' + item.apart));
  }

  /* TMDB's code of a language, in words; '' for one the browser has none for. */
  function languageName(code) {
    try {
      return new Intl.DisplayNames(['en'], { type: 'language', fallback: 'none' }).of(code) || '';
    } catch (e) {
      return '';
    }
  }

  /* What a screen reader adds to each of *items* that is read in the same words as another, a title
     and its line: its original title, its language where those differ, else which of them it is.
     '' for the rest. */
  function toldApart(items) {
    var keys = items.map(function (item) { return folded(item.title) + '|' + aboutLine(item); });
    var apart = items.map(function () { return ''; });
    keys.forEach(function (key, at) {
      if (keys.indexOf(key) !== at) return;
      var same = items.map(function (item, i) { return keys[i] === key ? i : -1; }).filter(function (i) { return i >= 0; });
      if (same.length < 2) return;
      var languages = new Set(same.map(function (i) { return items[i].language; }));
      var words = same.map(function (i) {
        var item = items[i];
        var language = languages.size > 1 && item.language ? languageName(item.language) : '';
        return [item.original_title ? 'original title ' + item.original_title : '', language ? 'in ' + language : ''].filter(Boolean).join(', ');
      });
      same.forEach(function (i, n) {
        var alone = words[n] && words.indexOf(words[n]) === words.lastIndexOf(words[n]);
        apart[i] = alone ? words[n] : [words[n], (n + 1) + ' of ' + same.length + ' with this name'].filter(Boolean).join(', ');
      });
    });
    return apart;
  }

  /* What a title is, under its name among the suggestions. */
  function aboutLine(item) {
    return item.subtitle || kindLine(item);
  }

  /* ── Motion ── */

  function moves(node) { return !core.reduceMotion() && !!node.animate; }

  /* The spring of the open bar; a browser without linear() eases instead. */
  function spring() { return core.token('--ease-spring', core.token('--ease-out', 'ease-out')); }

  function play(node, frames, ms, opts) {
    return node.animate(frames, Object.assign({ duration: ms, easing: core.token('--ease-out', 'ease-out') }, opts));
  }

  function rise(node, delay) {
    if (!moves(node)) return;
    play(node, [{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }], 220,
      { delay: delay || 0, fill: 'backwards' });
  }

  /* *node* starts from the box *from* on the screen and settles in its own place. */
  function grow(node, from) {
    if (!from || !from.height || !moves(node)) return;
    var to = node.getBoundingClientRect();
    if (!to.height) return;
    node.animate([
      { transform: 'translate(' + (from.left - to.left) + 'px, ' + (from.top - to.top) + 'px) scale(' + from.height / to.height + ')' },
      { transform: 'none' }
    ], { duration: 340, easing: spring() });
  }

  var KNOWN_BY = ['id', 'data-title-ref', 'data-mark', 'data-mark-toggle'];

  /* *node*, off the page or a copy of its own, set over *around* at *rect* to fade: a
     picture of what was there, in which nothing can be found or used. Its masks keep their ids,
     which the picture draws with. */
  function ghost(node, rect, around) {
    [node].concat(core.toArray(node.querySelectorAll('[id]:not(mask), [data-title-ref], [data-mark], [data-mark-toggle]')))
      .forEach(function (n) { KNOWN_BY.forEach(function (name) { n.removeAttribute(name); }); });
    (node.getAnimations ? node.getAnimations() : []).forEach(function (a) { a.cancel(); });
    node.inert = true;
    node.setAttribute('aria-hidden', 'true');
    node.style.left = rect.left - around.left + 'px';
    node.style.top = rect.top - around.top + 'px';
    node.style.width = rect.width + 'px';
    return node;
  }

  /* What still rises or dims inside *node* stops as it shows this instant, so a copy of it only
     fades: taken off the page, a transition would snap to its end and a rise would go on. */
  function holdStill(node) {
    if (!node.getAnimations) return;
    node.getAnimations({ subtree: true }).forEach(function (a) {
      if (!Number.isFinite(a.effect.getComputedTiming().endTime)) return;
      try { a.commitStyles(); } catch (e) { /* one on a part not drawn shows nothing to keep */ }
      a.cancel();
    });
  }

  function fadeAway(node, opacity, ms, shrink) {
    var a = play(node, [{ opacity: opacity, transform: 'none' }, { opacity: 0, transform: shrink ? 'scale(.95)' : 'none' }], ms,
      { fill: 'forwards' });
    a.onfinish = function () { node.remove(); };
    return a;
  }

  var glides = new WeakMap();

  /* How much of *node* shows through what dims it, up to *stop*. */
  function through(node, stop) {
    var shown = 1;
    for (var n = node; n && n !== stop; n = n.parentNode) {
      var o = parseFloat(getComputedStyle(n).opacity);
      if (o >= 0) shown *= o;
    }
    return shown;
  }

  /* Where a card stands this instant, even mid-flight, and how much of itself shows. */
  function look(held) {
    held.rect = held.node.getBoundingClientRect();
    held.opacity = [held.rising, held.moving].some(function (a) { return a && a.playState === 'running'; })
      ? parseFloat(getComputedStyle(held.node).opacity) : 1;
  }

  /* Looks at what *root* holds before the page changes around it; its next glide starts from there. */
  function note(root) {
    var g = glides.get(root);
    if (!g || !moves(root)) return;
    g.nodes.forEach(function (held) {
      look(held);
      held.noted = true;
    });
  }

  function riseIn(node, delay) {
    return play(node, [{ opacity: 0, transform: 'translateY(14px) scale(.97)' }, { opacity: 1, transform: 'none' }], 240,
      { delay: delay, fill: 'backwards' });
  }

  /* Make *root* hold *list*, [{ key, sig, make, update, keepFocus, late }], keeping the node of
     each key that stays; one redrawn with *keepFocus* keeps the focus it had. What stays glides from where it is on the screen this
     instant, even mid-flight; what is new rises, one *late* only once an answer is slow; what is gone fades. A change of
     *sig* redraws a node where it stands. *first* changes the page around them,
     once it is known where they are. *step* is how far apart, in ms, the new ones rise, and *from*
     how many rose before them; answers how many have now. */
  function glide(root, list, first, step, from) {
    var g = glides.get(root);
    if (!g) {
      g = { nodes: new Map(), leaving: new Map(), ghosts: el('div', 'results-ghosts') };
      g.ghosts.setAttribute('aria-hidden', 'true');
      g.ghosts.inert = true;
      root.parentNode.insertBefore(g.ghosts, root);
      glides.set(root, g);
    }
    var go = moves(root);
    var keep = new Set();
    list = list.filter(function (x) {
      if (keep.has(x.key)) return false;
      keep.add(x.key);
      return true;
    });

    // How much of the whole shows, dimmed while it waits: a copy taken out of it fades from that.
    var shown = go ? through(root, g.ghosts.parentNode) : 1;
    if (go) {
      g.nodes.forEach(function (held) {
        if (!held.noted) look(held);
        held.noted = false;
      });
    }
    if (first) first();
    var around = g.ghosts.getBoundingClientRect();
    var gone = []; // where leaving copies that show fade
    g.leaving.forEach(function (copy, key) { if (!copy.node.parentNode) g.leaving.delete(key); });
    g.nodes.forEach(function (held, key) {
      if (keep.has(key)) return;
      g.nodes.delete(key);
      held.node.remove();
      if (held.rect && go && near(held.rect)) {
        g.ghosts.appendChild(ghost(held.node, held.rect, around));
        g.leaving.set(key, { node: held.node, rect: held.rect, fade: fadeAway(held.node, held.opacity * shown * 0.9, 130, true) });
        if (held.opacity > 0.1) gone.push(held.rect);
      }
    });

    var fresh = [];
    list.forEach(function (x) {
      var held = g.nodes.get(x.key);
      if (!held) {
        held = { node: x.make(), late: !!x.late };
        g.nodes.set(x.key, held);
        var back = go && g.leaving.get(x.key);
        if (back) {
          // Gone a moment ago and back already, as when two answers land together: it stays, from
          // where its copy is and as faded as that is, rather than blink out and rise again.
          held.rect = back.rect;
          held.opacity = parseFloat(getComputedStyle(back.node).opacity) || 0;
          back.node.remove();
          g.leaving.delete(x.key);
        } else {
          fresh.push(held);
        }
      } else if (held.sig !== x.sig) {
        stopMoving(held);
        var node = x.make();
        var had = x.keepFocus && held.node.contains(document.activeElement);
        if (held.node.parentNode) held.node.replaceWith(node);
        held.node = node;
        var to = had && (node.querySelector('a') || node.querySelector('button') || node);
        if (to && to.focus) to.focus({ preventScroll: true });
      }
      held.sig = x.sig;
      if (x.update) x.update(held.node);
    });
    var after = null;
    for (var i = list.length - 1; i >= 0; i--) {
      var node = g.nodes.get(list[i].key).node;
      if (node.parentNode !== root || node.nextSibling !== after) root.insertBefore(node, after);
      after = node;
    }
    if (!go) return from || 0;

    // All are measured before any moves, so the page is laid out once. One still rising where it
    // was goes on rising: a slide would show at once what was to rise only later.
    var rising = new Set();
    list.forEach(function (x) {
      var held = g.nodes.get(x.key);
      if (!held.rect || !held.rising || held.rising.playState !== 'running' || fresh.indexOf(held) > -1) return;
      var now = held.node.getBoundingClientRect();
      if (Math.abs(now.left - held.rect.left) + Math.abs(now.top - held.rect.top) < 1) rising.add(held);
    });
    var still = [];
    list.forEach(function (x, i) {
      var held = g.nodes.get(x.key);
      if (!held.rect || fresh.indexOf(held) > -1 || rising.has(held)) return;
      stopMoving(held);
      // A heading over a card that only now arrives stays with it, which does not slide in.
      if (x.leads && list[i + 1] && fresh.indexOf(g.nodes.get(list[i + 1].key)) > -1) return;
      still.push(held);
    });
    still.forEach(function (held) { held.to = held.node.getBoundingClientRect(); });
    fresh.forEach(function (held) { held.to = held.node.getBoundingClientRect(); });
    still.forEach(function (held) { held.leaves = false; });
    still.forEach(function (held) {
      held.far = longTrip(held);
      held.leaves = held.far || still.some(function (other) { return other !== held && crosses(held, other); });
      if (held.leaves) gone.push(held.rect);
    });
    still.forEach(function (held) { slide(held, g.ghosts, around, gone, shown); });
    // A copy fading where one slides over it is gone the faster, before their words meet.
    g.leaving.forEach(function (copy) {
      var under = { rect: copy.rect, to: copy.rect };
      if (still.some(function (held) { return !held.leaves && crosses(held, under); })) copy.fade.playbackRate = 2.5;
    });
    // What only now arrives waits, too, for one sliding away from its place.
    var vacated = gone.concat(still.filter(function (held) { return !held.leaves; }).map(function (held) { return held.rect; }));
    // What arrives comes as one set, in order: where one of it must wait, all of it does.
    var wait = fresh.some(function (held) { return near(held.to) && clearOf(held.to, vacated); }) ? CLEAR_MS : 0;
    var n = from || 0;
    fresh.forEach(function (held) {
      if (!near(held.to)) return;
      held.rising = riseIn(held.node, wait + (held.late ? LATE_MS : 0) + Math.min(n++, 10) * (step || 22));
    });
    return n;
  }

  var CLEAR_MS = 100; // by then a leaving copy, fading out over 130 to 160 ms, is all but gone
  var LATE_MS = 150; // what stands in for an answer shows only once the answer is this late

  function near(rect) { return rect.bottom > -200 && rect.top < window.innerHeight + 200; }

  /* Whether boxes *a* and *b* share more than a sliver. */
  function meets(a, b) {
    return Math.min(a.right, b.right) - Math.max(a.left, b.left) > 6 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 6;
  }

  /* What arrives at *rect* waits for what fades there, so two never show in the same place. */
  function clearOf(rect, gone) {
    return gone.some(function (r) { return meets(r, rect); }) ? CLEAR_MS : 0;
  }

  /* What glide keeps of *from*'s children, given to *to*, so that the same cards move between a
     row and a grid and their posters do not load again. */
  function handOver(from, to) {
    var was = glides.get(from);
    if (!was || !was.nodes.size) return;
    if (!glides.has(to)) glide(to, []);
    var now = glides.get(to);
    now.nodes = was.nodes;
    was.nodes = new Map();
  }

  function stopMoving(held) {
    if (held.moving) held.moving.cancel();
    if (held.rising) held.rising.cancel();
    held.moving = held.rising = null;
  }

  /* A trip long enough to cross other posters. */
  function longTrip(held) {
    var dx = Math.abs(held.rect.left - held.to.left);
    var dy = Math.abs(held.rect.top - held.to.top);
    return dx > held.to.width * 2.1 || (dy > 40 && dx > held.to.width * 0.6) || dy > 160;
  }

  /* Where *held* is a share *t* of the way along its slide; one that only now arrives is in place. */
  function along(held, t) {
    var from = held.rect && !held.leaves ? held.rect : held.to;
    var to = held.to;
    var x = from.left + (to.left - from.left) * t;
    var y = from.top + (to.top - from.top) * t;
    return { left: x, top: y, right: x + to.width, bottom: y + to.height };
  }

  /* Whether *a*, sliding, passes through *b* on the way: two neighbours swapping places do. */
  function crosses(a, b) {
    if (Math.abs(a.rect.left - a.to.left) + Math.abs(a.rect.top - a.to.top) < 1) return false;
    return [0.25, 0.5, 0.75].some(function (t) { return meets(along(a, t), along(b, t)); });
  }

  function slide(held, ghosts, around, gone, shown) {
    var from = held.rect;
    var to = held.to;
    var opacity = held.opacity;
    var dx = from.left - to.left;
    var dy = from.top - to.top;
    var delay = 0;
    if (Math.abs(dx) + Math.abs(dy) < 1 && opacity > 0.98) return;
    if (!near(from) && !near(to)) return;
    // It would cross other posters: it leaves where it was and arrives in place.
    if (held.leaves) {
      var left = ghosts.appendChild(ghost(core.copy(held.node), from, around));
      fadeAway(left, opacity * shown, 160, false);
      opacity = 0;
      // A nudge from the way it came; not from a neighbour's place, where it would print over it.
      dx = held.far ? Math.max(-20, Math.min(20, dx)) : 0;
      dy = held.far ? Math.max(-14, Math.min(14, dy)) : 0;
      delay = clearOf(to, gone);
    }
    held.moving = held.node.animate([
      { transform: 'translate(' + dx + 'px, ' + dy + 'px)', opacity: opacity },
      { transform: 'none', opacity: 1 }
    ], { duration: 300, easing: spring(), delay: delay, fill: 'backwards' });
  }

  /* ── Pieces of the results ── */

  function groupHead(title, count, of) {
    var head = el('div', 'results-group__head');
    var h = el('h2', 'results-group__title', title);
    // Takes focus after a retry has replaced the button that had it.
    h.tabIndex = -1;
    head.appendChild(h);
    head.appendChild(el('span', 'results-group__count'));
    setCount(head, count, of);
    return head;
  }

  /* A category's name inside a sentence: "action", "TV movie". */
  function lower(name) { return name.replace(/\S*[a-z]\S*/g, function (word) { return word.toLowerCase(); }); }

  /* "3 titles", or "60 of 297 titles" where more were found than are shown. */
  function setCount(head, count, of) {
    head.querySelector('.results-group__count').textContent =
      typeof count !== 'number' ? '' : (of > count ? count.toLocaleString('en-GB') + ' of ' : '') + core.plural(of > count ? of : count, 'title');
  }

  function times(n, make) {
    var all = [];
    while (all.length < n) all.push(make(all.length));
    return all;
  }

  function skeleton() {
    var card = el('div', 'watch-card watch-card--skel');
    card.setAttribute('aria-hidden', 'true');
    card.appendChild(el('span', 'skel skel--poster'));
    card.appendChild(el('span', 'skel skel--line'));
    return card;
  }

  function failure(text, retry) {
    var line = el('p', 'results-fail');
    line.setAttribute('role', 'alert');
    line.appendChild(el('span', '', text));
    var again = el('button', 'watch-results__retry');
    again.type = 'button';
    again.appendChild(MM.dom.icon('i-rotate-right'));
    again.appendChild(document.createTextNode('Try again'));
    again.addEventListener('click', retry);
    line.appendChild(again);
    return line;
  }

  /* The line under the library group when TMDB is not set up. */
  function hint(data) {
    var line = el('p', 'results-hint');
    line.appendChild(MM.dom.icon('i-circle-info'));
    var text = el('span');
    var link = data.is_admin ? safePath(data.settings_tmdb_href) : '';
    if (link) {
      text.appendChild(document.createTextNode(
        'Only your library is searched. Connect TMDB to find titles you don’t have yet. '));
      var a = el('a', '', 'Set up TMDB');
      a.href = link;
      text.appendChild(a);
    } else {
      text.textContent = data.is_admin
        ? 'Only your library is searched. Connect TMDB to find titles you don’t have yet.'
        : 'Only titles already in the library can be found right now.';
    }
    line.appendChild(text);
    return line;
  }

  function initials(name) {
    return String(name || '').split(/\s+/).map(function (w) { return w.charAt(0); }).slice(0, 2).join('');
  }

  /* A person's round photo, or their initials where there is none or it does not load.
     *eager* is for the one in view at once; the rest wait until they near the screen. */
  function face(url, name, eager) {
    var node = el('span', 'watch-face');
    node.setAttribute('aria-hidden', 'true');
    var src = safePath(url);
    if (src) {
      var img = el('img');
      img.src = src;
      img.alt = '';
      if (!eager) img.loading = 'lazy';
      img.decoding = 'async';
      img.setAttribute('data-broken-on-error', '');
      node.appendChild(img);
    }
    node.appendChild(name ? el('span', 'watch-face__letters', initials(name)) : MM.dom.icon('i-user'));
    return node;
  }

  /* These are drawn 30 to 64 px wide, so the smallest TMDB size is plenty. */
  function small(url, item) {
    var src = safePath(url);
    var node = core.standIn(el('span', 'watch-mini'), item, src);
    if (src) {
      var img = el('img');
      img.src = src.replace(/^(\/api\/watch\/img\/tmdb\/)w(?:342|500|780|1280)\//, '$1w185/');
      img.alt = '';
      img.loading = 'lazy';
      img.decoding = 'async';
      img.setAttribute('data-broken-on-error', '');
      node.appendChild(img);
    }
    return node;
  }

  // As the server's own search reads them.
  var LETTERS = { 'æ': 'ae', 'œ': 'oe', 'ø': 'o', 'đ': 'd', 'ð': 'd', 'þ': 'th', 'ł': 'l', 'ħ': 'h', 'ı': 'i', 'ß': 'ss', '&': 'and' };
  var APOSTROPHE = /[\p{M}'’‘ʼ′`´]/u;

  /* The letters and digits of *text*, without case or accents; "&" is "and". */
  function folded(text) {
    return String(text || '').toLowerCase().replace(/[ʼ™℠]/g, '').normalize('NFKD')
      .replace(/[æœøđðþłħıß&]/g, function (char) { return LETTERS[char]; }).replace(/[^\p{L}\p{N}]/gu, '');
  }

  /* Where *typed* begins a word of *text*, as [from, to], or null; spaces, accents and
     punctuation are the same with or without. */
  function place(text, typed) {
    var want = folded(typed);
    // Nothing but punctuation is taken as it is.
    if (!want) return typed && text.indexOf(typed) === 0 ? [0, typed.length] : null;
    var plain = '';
    var from = []; // of each letter of plain, its place in text
    var to = [];
    var first = []; // whether it begins a word
    var inWord = false;
    text.replace(/[\s\S]/gu, function (char, at) {
      var letters = folded(char);
      for (var i = 0; i < letters.length; i++) {
        first.push(!i && (!inWord || char === '&'));
        from.push(at);
        to.push(at + char.length);
      }
      plain += letters;
      // An accent of its own and an apostrophe are inside their word.
      inWord = char !== '&' && (letters !== '' || (inWord && APOSTROPHE.test(char)));
      return char;
    });
    for (var at = plain.indexOf(want); at > -1; at = plain.indexOf(want, at + 1)) {
      if (first[at]) return [from[at], to[at + want.length - 1]];
    }
    return null;
  }

  /* *text*, what was typed standing out in it where it begins a word. */
  function marked(text, typed) {
    var b = el('b');
    var at = typed ? place(text, typed) : null;
    if (!at) {
      b.textContent = text;
      return b;
    }
    b.appendChild(document.createTextNode(text.slice(0, at[0])));
    b.appendChild(el('em', '', text.slice(at[0], at[1])));
    b.appendChild(document.createTextNode(text.slice(at[1])));
    return b;
  }

  function begins(text, typed) { return place(String(text || ''), typed) !== null; }

  /* A key of an input method. Safari sends the one that ends it after the end. */
  function composing(e) { return e.isComposing || e.keyCode === 229; }

  function initSearch() {
    var input = byId('watch-search');
    var clear = byId('watch-search-clear');
    var browse = byId('watch-browse');
    var results = byId('watch-results');
    var status = byId('watch-search-status');
    var sheet = byId('watch-sheet');
    var veil = byId('watch-veil');
    var token = byId('watch-search-token');
    var hintText = byId('watch-search-hint');
    if (!input || !clear || !browse || !results || !status || !sheet || !veil || !token || !hintText) return;
    var box = input.closest('.watch-search');
    var bar = box.closest('.wbar');
    var page = byId('watch-page');
    var address = window.MMWatch.address;
    var explore = window.MMWatch.explore;
    var data = core.pageData();
    var outTitle = 'Not in your library';

    var view = results.hidden ? 'browse' : 'results'; // what stands under the bar: browse, results or page
    var timer = null;
    var hiding = null;
    var current = null; // the search being shown; a reply for any other is dropped
    var last = null; // the search shown last, for coming back to it
    var live = null; // what the results hold: { kind, node, ... }
    var tokened = false;
    var sheetOn = false;
    var sheetShows = null; // the sheet coming in, once the results under it have gone
    var sheetOf = null; // what the sheet was drawn from: { all, waiting }
    var outdated = false; // the library went empty, or has something now, since
    var emptied = false; // the step back to what an emptied search was typed over is on its way; a slow one lands at any time
    var emptiedTimer = null;
    var composed = ''; // what was typed last, where a word in it is still being composed
    var picked = null; // the option the arrow keys stand on
    var stopIds = 0;
    var people = new Map(); // everybody a search has named, by id
    var ai = window.MMWatch.ask || null;
    var downloads = window.MMWatch.downloading || null;
    var shownDownloads = ''; // those of them the search was last drawn with
    var evening = null; // Tonight, once drawn
    var asking = null; // the place of a question over the results
    var ordinary = null; // what parts it from them
    var recorded = ''; // the search kept last
    var ownWords = ''; // what was typed or pressed last on this page: other words came with the address
    var shutByKey = false; // a phone's field shut by Escape, the focus left in it so that Tab goes on from there

    function canExplore() { return data.tmdb_configured === true; }

    /* ── The bar ── */

    function focused() { return document.activeElement === input; }

    function sync() {
      var on = focused() && !shutByKey;
      var was = box.classList.contains('is-focus');
      box.classList.toggle('is-focus', on);
      box.classList.toggle('has-value', !!input.value);
      box.classList.toggle('has-token', tokened);
      syncPill();
      box.classList.toggle('is-open', on || !!input.value || tokened);
      // A phone's field that shuts goes back into its button as it came out of it (the CSS's watch-search-shrink).
      if (on) shut(false);
      else if (was && !box.classList.contains('is-open') && phone.matches && !core.reduceMotion()) shut(true);
      // Another script may have hidden it; whether it shows is the bar's to say.
      clear.hidden = false;
      roomBack();
    }

    var shutTimer = null;
    function shut(on) {
      clearTimeout(shutTimer);
      box.classList.toggle('is-shutting', on);
      // Past its end, in case it never plays.
      if (on) shutTimer = setTimeout(function () { shut(false); }, core.tokenMs('--dur', 200) + 100);
      roomBack();
    }

    /* The field took the meter's room while it was out, and the meter gave up its words for it;
       fitting only ever takes words away, so once the field is back in its button it fits anew. */
    var squeezing = false;
    function roomBack() {
      var was = squeezing;
      squeezing = box.matches('.is-open, .is-focus, .is-shutting');
      if (was && !squeezing) window.requestAnimationFrame(fitAgain);
    }
    box.addEventListener('animationend', function (e) { if (e.target === box && e.animationName === 'watch-search-shrink') shut(false); });

    /* ── Where it stands in the bar ── */

    var phone = window.matchMedia('(max-width: 699.98px)');
    var meter = bar.querySelector('.space-meter');
    var end = bar.querySelector('.nav-end'); // the meter's and the profile button's island

    /* The field stays between what is on either side, however large a person has text;
       where that leaves too little, or cuts the meter's figure, the meter drops the words
       beside its figure, and then that too, till the width or the words change. */
    function fitBetween() {
      if (short()) bar.classList.add('is-snug');
      if (short()) bar.classList.add('is-tight');
      short(); // the room that left
      bar.classList.add('is-fit');
    }

    function short() {
      var brand = bar.querySelector('.brand');
      var l = brand.offsetLeft + brand.offsetWidth + 2;
      var r = end.offsetLeft - 2;
      bar.style.setProperty('--l', l + 'px');
      bar.style.setProperty('--r', r + 'px');
      if (!meter) return false;
      var figure = meter.querySelector('.space-meter__free');
      return !phone.matches ? r - l < 200 : !!figure && figure.scrollWidth > figure.clientWidth + 1;
    }

    function fitAgain() {
      bar.classList.remove('is-snug', 'is-tight');
      fitBetween();
    }

    function setPending(on) { box.classList.toggle('is-pending', on); }

    var hintIn = null; // the new words coming in

    function setHint(text) {
      if (hintText.textContent === text) return;
      // Words still waiting for the old ones to go were never seen: they change and keep their turn.
      var unseen = hintIn && hintIn.playState === 'running' && hintIn.currentTime < HINT_IN_DELAY_MS;
      if (!unseen) {
        var old = box.querySelector('.watch-search__ph.is-old');
        if (old) old.remove();
        // Words not in view, as a phone's field grows (the CSS holds them back), change unseen.
        var seen = getComputedStyle(hintText).opacity;
        if (moves(hintText) && !input.value && Number(seen) > 0) {
          if (hintIn) hintIn.cancel();
          old = hintText.cloneNode(true);
          old.removeAttribute('id');
          old.classList.add('is-old');
          hintText.parentNode.insertBefore(old, hintText);
          play(old, [{ opacity: seen, transform: 'none' }, { opacity: 0, transform: 'translateY(-12px)' }], HINT_OUT_MS,
            { fill: 'forwards' }).onfinish = old.remove.bind(old);
          hintIn = play(hintText, [{ opacity: 0, transform: 'translateY(12px)' }, { opacity: 1, transform: 'none' }], 240,
            { delay: HINT_IN_DELAY_MS, fill: 'backwards' });
        }
      }
      hintText.textContent = text;
    }

    function example(i) { return 'Try “' + EXAMPLES[i] + '”'; }

    /* Whether the field shows all of *text*. */
    function fits(text) {
      var was = hintText.textContent;
      hintText.textContent = text;
      var ok = !(hintText.scrollWidth > hintText.clientWidth);
      hintText.textContent = was;
      return ok;
    }

    function rest() {
      if (tokened) return 'Search again';
      return fits(LABEL) ? LABEL : SHORT_LABEL;
    }

    function restHint() { setHint(rest()); }

    /* One round of examples once the page has settled, then it rests. */
    function showExamples() {
      if (!canExplore() || core.reduceMotion()) return;
      var n = 0;
      var tick = window.setInterval(function () {
        if (focused() || input.value || tokened) { window.clearInterval(tick); return; }
        if (document.hidden) return;
        while (n < EXAMPLES.length && !fits(example(n))) n++;
        if (n === EXAMPLES.length) {
          window.clearInterval(tick);
          restHint();
          return;
        }
        setHint(example(n++));
      }, EXAMPLE_MS);
    }

    function setToken(what) {
      tokened = !!what;
      token.hidden = !what;
      token.textContent = '';
      if (what) {
        var chip = el('span');
        chip.appendChild(what.face !== undefined ? face(what.face, what.person, true) : what.icon);
        chip.appendChild(el('span', 'watch-search__name', what.name));
        token.appendChild(chip);
        if (moves(chip)) chip.animate([{ opacity: 0, transform: 'scale(.7)' }, { opacity: 1, transform: 'none' }], { duration: 260, easing: spring() });
      }
      sync();
      // The words it makes room for do not move a second time.
      hintText.textContent = rest();
    }

    /* ── The sheet ── */

    function option(node, key) {
      node.setAttribute('id', 'watch-option-' + key);
      node.classList.add('watch-option');
      node.setAttribute('role', 'option');
      node.setAttribute('aria-selected', 'false');
      node.setAttribute('tabindex', '-1');
      return node;
    }

    function staged(node, ms) {
      node.classList.add('is-staged');
      node.style.animationDelay = ms + 'ms';
      return node;
    }

    function pill(className, iconName, text, act) {
      var b = el('button', className);
      b.type = 'button';
      b.appendChild(MM.dom.icon(iconName));
      b.appendChild(el('span', '', text));
      b.addEventListener('click', function () { act(text); });
      return b;
    }

    function tryButton(text) { return pill('watch-try', 'i-magnifying-glass', text, fill); }

    function recentButton(text) { return pill('watch-try watch-try--row', 'i-clock-rotate-left', text, fill); }

    /* One made for the person, which is asked. */
    function phraseButton(text) { return pill('watch-try watch-try--ai', 'i-sparkles', text, fillAsk); }

    function personTile(p, i) {
      var b = option(el('button', 'watch-person'), 'person-' + p.person_id);
      b.type = 'button';
      var photo = face(p.profile_url, p.name);
      b.appendChild(photo);
      b.appendChild(el('span', 'watch-person__name', p.name));
      b.appendChild(el('span', 'watch-person__count', core.plural(p.titles, 'title')));
      b.addEventListener('click', function () { explore.openPerson(p, photo); });
      return staged(b, 130 + i * 22);
    }

    function genreTile(genre, i) {
      var fav = isFavourite(genre.id);
      var b = option(el('button', 'watch-tile' + (fav ? ' watch-tile--fav' : '')), 'genre-' + genre.id);
      b.type = 'button';
      b.appendChild(explore.icon(genre.id));
      var shown = genre.short || genre.name;
      var name = el('b', '', shown);
      // The visible word leads the spoken name, so a voice command that says it finds the tile.
      var called = shown === genre.name ? genre.name : shown + ', ' + genre.name;
      if (fav) {
        var text = b.appendChild(el('span', 'watch-tile__text'));
        text.appendChild(name);
        text.appendChild(el('small', '', 'You watch a lot'));
        b.setAttribute('aria-label', called + ', one of your favourites');
      } else {
        b.appendChild(name);
        b.setAttribute('aria-label', called);
      }
      b.addEventListener('click', function () { explore.openGenre(genre.id, {}, name); });
      return staged(b, 40 + Math.min(i, 11) * 16);
    }

    /* Shuts the sheet and leads to all the library's titles, over what is open. */
    function openLibrary() {
      leaveSheet();
      window.MMWatch.expand.library('', '', { fromSearch: true });
    }

    function allWords(n) { return 'All ' + core.plural(n, 'title'); }

    document.addEventListener('mm:watch-total', function (e) {
      data.library_total = e.detail.total;
      var link = byId('watch-option-library');
      if (link && data.library_total) numberRow(link, data.library_total, allWords(data.library_total));
      else if (link) link.remove();
      if (!link || !data.library_total) outdated = true;
    });

    /* A row of Your library with its number at the right, where there is one. */
    function numberRow(row, n, called) {
      var small = row.querySelector('small');
      if (n && !small) small = row.appendChild(el('small'));
      if (small) small.textContent = n || '';
      row.setAttribute('aria-label', called);
    }

    /* What is only looked for is not on its way. */
    function countComing() {
      var row = byId('watch-option-downloads');
      if (!row) return;
      var state = downloads && window.MM.downloading.last();
      var n = ((state && state.rows) || []).filter(function (r) { return r.state !== 'looking' && r.state !== 'later'; }).length;
      numberRow(row, n, n ? 'Downloads, ' + n + ' on the way' : 'Downloads');
    }

    function drawLibrary(into, again) {
      var nodes = [];
      var n = data.library_total;
      if (n && data.grids && data.grids.library) {
        var all = option(pill('watch-try watch-try--row', 'i-table-cells-large', 'All titles', openLibrary), 'library');
        numberRow(all, n, allWords(n));
        nodes.push(all);
      }
      var link = option(el('a', 'watch-try watch-try--row'), 'downloads');
      link.setAttribute('href', '/?dl=1');
      link.setAttribute('data-dl-open', '');
      link.appendChild(MM.dom.icon('i-download'));
      link.appendChild(el('span', '', 'Downloads'));
      nodes.push(link);
      var wrap = into.appendChild(el('div', 'watch-sheet__lib'));
      drawPart(wrap, 'Your library', 'watch-tries', again ? nodes : nodes.map(function (b, i) { return staged(b, 130 + i * 22); }));
      countComing();
    }

    function outline(className, parts) {
      var node = el('div', className);
      node.setAttribute('aria-hidden', 'true');
      parts.forEach(function (part) { node.appendChild(el('span', part)); });
      return node;
    }

    function tileOutline() { return outline('watch-tile--skel skel', []); }

    function personOutline() {
      return outline('watch-person watch-person--skel', ['watch-face skel skel--circle', 'skel skel--line', 'skel skel--line']);
    }

    /* A heading in *into* over *nodes*, in the row or list *className*. *beside* stands
       at the heading's end. */
    function drawPart(into, title, className, nodes, beside) {
      if (!nodes.length) return null;
      var part = el('div', className);
      part.setAttribute('role', 'group');
      part.setAttribute('aria-label', title);
      nodes.forEach(function (node) { part.appendChild(node); });
      var head = el('p', 'watch-sheet__title', title);
      if (beside) {
        var line = el('div', 'watch-sheet__head');
        line.appendChild(head);
        line.appendChild(beside);
        into.appendChild(line);
      } else {
        into.appendChild(head);
      }
      into.appendChild(part);
      return part;
    }

    /* What the AI knows, as the sheet is drawn from it. */
    function assist() { return (ai && ai.state()) || null; }

    function drawTonight(into, knows) {
      if (!evening) {
        evening = window.MMWatch.tonight.make({
          hidden: knows.tonightHidden,
          option: option,
          pick: pick,
          say: function (text) { status.textContent = text; },
          gone: function () { if (picked && !shows(picked)) pick(null); },
          open: function (item) {
            var detail = window.MMWatch.detail;
            if (!detail) return false;
            leaveSheet();
            // On a phone the focus would bring its keyboard back.
            detail.open(item.ref, { origin: core.coarsePointer() ? null : input, title: item.title, kind: item.kind, season: item.season || undefined });
            return true;
          }
        });
      }
      evening.follow(!!knows.tonightHidden);
      evening.place().forEach(function (node) { into.appendChild(node); });
    }

    function shows(node) { return node.isConnected && node.getClientRects().length > 0; }

    /* The person's own searches, and how to have them forgotten. */
    function drawRecent(into, list, again) {
      var wipe = option(el('button', 'txt', 'Clear'), 'clear-recent');
      wipe.type = 'button';
      wipe.setAttribute('aria-label', 'Clear recent searches');
      var part = drawPart(into, 'Recent', 'watch-tries', list.map(function (text, i) {
        var b = option(recentButton(text), 'recent-' + i);
        return again ? b : staged(b, 20 + i * 22);
      }), wipe);
      if (!part) return;
      var wrap = el('div', 'watch-recent');
      var inner = wrap.appendChild(el('div'));
      into.insertBefore(wrap, part.previousElementSibling);
      inner.appendChild(part.previousElementSibling);
      inner.appendChild(part);
      wipe.addEventListener('click', function () { clearRecent(wrap, wipe); });
    }

    function clearRecent(wrap, wipe) {
      if (wipe.hasAttribute('aria-busy')) return;
      wipe.setAttribute('aria-busy', 'true');
      ai.forget().then(function () {
        recorded = '';
        status.textContent = 'Your recent searches are cleared';
        wrap.classList.add('is-gone');
        wrap.inert = true;
        pick(null);
        setTimeout(function () {
          // The phrases were made from them.
          if (wrap.isConnected) drawSheet(sheetOf.all, sheetOf.waiting);
        }, core.reduceMotion() ? 0 : core.tokenMs('--dur-slow', 250));
      }, function (err) {
        wipe.removeAttribute('aria-busy');
        core.toast(MM.api.messageOf(err, 'Couldn’t clear your searches. Try again.'), { variant: 'error' });
      });
    }

    /* *first*: there is an AI, so the person's own phrases stand here where there are any. */
    function drawTries(into, first, knows, again, delay) {
      var own = first && knows.phrases.length > 0;
      var texts = own ? knows.phrases : TRIES;
      drawPart(into, knows && knows.recent.length ? 'Or try' : 'Try', 'watch-tries', texts.map(function (text, i) {
        var b = option(own ? phraseButton(text) : tryButton(text), 'try-' + i);
        return again ? b : staged(b, delay + i * 22);
      }), own ? el('small', '', 'From what you’ve watched and searched') : null);
    }

    /* The person's own taste, made with the page from their plays and ratings; null where their
       history is not to be used. */
    function mine() { return !!data.taste && data.taste.personal === true; }

    /* What their taste suggests, at the top, with the AI's phrases for them where there are any.
       Nothing here asks the AI: "More like" and a phrase ask only when pressed. */
    function drawForYou(into, knows, again) {
      var taste = data.taste;
      var nodes = [];
      (taste.chips || []).forEach(function (c) {
        var b = el('button', 'watch-try watch-try--for');
        if (c.kind === 'genre') {
          b.appendChild(explore.icon(c.genre));
          var label = b.appendChild(el('span', '', c.text));
          b.addEventListener('click', function () { explore.openGenre(c.genre, { type: c.type, sort: c.sort }, label); });
        } else if (c.kind === 'person') {
          var photo = b.appendChild(face(c.profile_url, c.name));
          b.appendChild(el('span', '', c.text));
          b.addEventListener('click', function () { explore.openPerson(c, photo); });
        } else {
          return;
        }
        nodes.push(b);
      });
      var liked = taste.like;
      if (liked && canLike(liked.ref)) {
        var b = el('button', 'watch-try watch-try--for watch-try--ai');
        b.appendChild(MM.dom.icon('i-sparkles'));
        b.appendChild(el('span', '', liked.text));
        b.addEventListener('click', function () { leaveSheet(); like(liked.ref, liked.name, liked.poster_url); });
        // Second, after their first category.
        nodes.splice(Math.min(1, nodes.length), 0, b);
      }
      var phrases = knows && knows.available && knows.personal !== false ? (knows.phrases || []).slice(0, 2) : [];
      phrases.forEach(function (text) { nodes.push(phraseButton(text)); });
      drawPart(into, 'For you', 'watch-tries', nodes.map(function (b, i) {
        b.type = 'button';
        option(b, 'for-' + i);
        return again ? b : staged(b, 20 + i * 22);
      }), el('small', '', 'From what you watch'));
    }

    /* Someone with too little watched yet: plain searches to start from. */
    function drawNewcomer(into, again) {
      drawPart(into, 'Try', 'watch-tries', TRIES.map(function (text, i) {
        var b = option(tryButton(text), 'try-' + i);
        return again ? b : staged(b, 60 + i * 22);
      }));
      into.appendChild(el('p', 'watch-sheet__hint', 'Watch a few things and ideas for you will show here.'));
    }

    /* The categories that lead: the usual ones, or the first of the person's own order. Only the
       order is theirs: all of them show. */
    function leading(genres) {
      if (!ownOrder()) return FIRST.map(function (id) { return genres.filter(function (g) { return g.id === id; })[0]; }).filter(Boolean);
      return byTaste(genres).slice(0, FIRST.length);
    }

    function ownOrder() { return mine() && Array.isArray(data.taste.order); }

    function byTaste(genres) {
      var order = data.taste.order;
      var at = function (g) { var i = order.indexOf(g.id); return i < 0 ? order.length : i; };
      return genres.slice().sort(function (a, b) { return at(a) - at(b); });
    }

    function isFavourite(id) { return mine() && (data.taste.favourites || []).indexOf(id) !== -1; }

    function peopleComing() {
      try { return !window.localStorage.getItem(NO_PEOPLE); } catch (e) { return true; }
    }

    function rememberPeople(all) {
      if (!all.library) return; // could not be had
      try {
        if (all.people.length) window.localStorage.removeItem(NO_PEOPLE);
        else window.localStorage.setItem(NO_PEOPLE, '1');
      } catch (e) { /* storage blocked */ }
    }

    /* Draw the sheet from the categories and people of *all*; *waiting*: they are
       on their way, and their place is held. */
    function drawSheet(all, waiting) {
      // Under the person's eyes the AI's part neither comes nor changes, save by their own hand.
      var knows = sheetOn && sheetOf && !sheet.querySelector('.watch-recent.is-gone') ? sheetOf.knows : assist();
      if (!outdated && sheetOf && sheetOf.all === all && sheetOf.waiting === waiting && sheetOf.knows === knows) return;
      // Drawn anew under the person's eyes, what stays does not come in again.
      var again = sheetOn && !!sheetOf;
      var at = picked && sheet.contains(picked) ? picked.id : null;
      sheetOf = { all: all, waiting: waiting, knows: knows };
      outdated = false;
      var first = leading(all.genres);
      var more = all.genres.filter(function (g) { return first.indexOf(g) === -1; });
      if (ownOrder()) more = byTaste(more);
      var categories = first.concat(more);
      var folk = all.people.slice(0, PEOPLE);
      var held = waiting && peopleComing();
      if (!waiting) rememberPeople(all);
      var offers = !!knows && knows.available;
      sheet.textContent = '';
      // Two columns where there is room, else one after the other (the CSS).
      var left = sheet.appendChild(el('div', 'watch-sheet__col watch-sheet__col--own'));
      var right = sheet.appendChild(el('div', 'watch-sheet__col watch-sheet__col--more'));
      if (knows && knows.recent.length) drawRecent(left, knows.recent, again);
      else if (knows && knows.records) drawNoRecent(left);
      drawLibrary(left, again);
      if (!data.taste) {
        // Their history is not to be used: the plain searches stand where their taste would.
        drawTries(right, offers, knows, again, 60);
      } else if (mine()) {
        drawForYou(right, knows, again);
      } else {
        drawNewcomer(right, again);
      }
      if (knows && knows.tonight) drawTonight(right, knows);
      if (!waiting && !explore.known()) right.appendChild(categoriesFailed());
      else {
        drawPart(right, 'Browse by category', 'watch-tiles', waiting ? times(CATEGORY_SPOTS, tileOutline) : categories.map(genreTile),
          ownOrder() && !waiting ? el('small', '', 'Most watched first') : null);
      }
      drawPart(right, 'People in your library', 'watch-people', held ? times(PEOPLE, personOutline) : folk.map(personTile));
      if (at) pick(byId(at));
    }

    /* History is kept and nothing is in it yet; a narrow sheet leaves this out (the CSS). */
    function drawNoRecent(into) {
      var wrap = into.appendChild(el('div', 'watch-recent watch-recent--none'));
      var inner = wrap.appendChild(el('div'));
      inner.appendChild(el('p', 'watch-sheet__title', 'Recent'));
      inner.appendChild(el('p', 'watch-sheet__hint', 'What you search for shows here.'));
    }

    /* In the categories' place: a line that says they could not be had, and an option to ask again.
       The sheet drawn again keeps the same line, no longer an alert, so it is said once; a retry
       that fails says so anew. */
    var categoriesLine = null;
    function categoriesFailed() {
      if (categoriesLine) {
        categoriesLine.removeAttribute('role');
        return categoriesLine;
      }
      categoriesLine = failure(CATEGORIES_FAILED, function () {
        categoriesLine = null;
        drawSheet(explore.all(), true);
        explore.categories().then(function (all) { drawSheet(all, false); });
      });
      option(categoriesLine.querySelector('button'), 'retry');
      return categoriesLine;
    }

    function openSheet(on) {
      on = on && canExplore() && !input.value && !tokened;
      if (on) explore.categories().then(function (all) { drawSheet(all, false); });
      if (on === sheetOn) return;
      if (on) {
        var preview = window.MMWatch.preview;
        if (preview && preview.close) preview.close();
        drawSheet(explore.all(), !explore.known());
        sheet.scrollTop = 0;
        setHint(ai && ai.available() ? ASK_HINT : example(0));
        if (ai) ai.load();
      }
      sheetOn = on;
      clearTimeout(sheetShows);
      var wait = on ? leftUntil - Date.now() : 0;
      // It comes in once the results leaving under it have gone.
      if (wait > 0) sheetShows = setTimeout(function () { if (sheetOn) dress(true); }, wait);
      else dress(on);
      clear.setAttribute('aria-label', on ? 'Close search' : 'Clear search');
      sheet.inert = !on;
      // Hidden from assistive tech, not made inert: that would restyle every card on the page. The
      // veil stays to be pressed: it closes the sheet, where a press through it would open what is under it.
      if (window.MM.inertPage) {
        // A preview of one of its cards, and the menu opened from that, stand over it and stay in reach.
        if (on) window.MM.inertPage.hold(bar, [browse, byId('watch-all'), veil].filter(Boolean), overSheet);
        else window.MM.inertPage.release(bar);
      }
      sayList();
      pick(null);
      if (!on && evening) evening.settle();
    }

    function dress(on) {
      page.classList.toggle('is-sheet-on', on);
      document.documentElement.classList.toggle('has-sheet', on);
      sheet.classList.toggle('is-on', on);
    }

    function leaveSheet() {
      openSheet(false);
      input.blur();
    }

    /* With nothing left to undo, the sheet closes, and a phone's field, which covers the bar, shuts
       into its button; the focus stays in it, so Tab goes on from here and not from the page's top. */
    function shutField() {
      openSheet(false);
      if (!phone.matches) return;
      shutByKey = true;
      sync();
    }
    function reopen() {
      shutByKey = false;
      sync();
    }

    /* The keyboard of a phone covers the bottom of the window, not of the page, and can push
       what is seen of it down. */
    function fitSheet() {
      var seen = window.visualViewport;
      if (!seen) return;
      bar.style.setProperty('--seen', Math.round(seen.height) + 'px');
      bar.style.setProperty('--seen-top', Math.round(seen.offsetTop) + 'px');
    }

    /* ── What stands under the bar ── */

    /* The rows fade and shrink behind what replaces them, and grow back. *atOnce*: they go
       without it, whose drawing over the whole page would cost a flight above it its frames.
       *until*: a promise they wait for to come back, for the same reason. */
    function show(to, atOnce, until) {
      if (view === to) return;
      var was = view;
      view = to;
      if (to === 'browse') {
        clearTimeout(hiding);
        var left = leave();
        hideAsk();
        results.hidden = true;
        if (until && moves(browse)) until.then(growBack, growBack);
        // The rows come back once the results have gone from over them.
        else if (left) setTimeout(growBack, LEAVE_MS);
        else growBack();
        return;
      }
      results.hidden = false;
      if (was !== 'browse' || browse.hidden) return;
      function gone() {
        browse.hidden = true;
        browse.classList.remove('is-off');
      }
      if (moves(browse) && !atOnce) {
        browse.classList.add('is-off');
        hiding = setTimeout(gone, core.tokenMs('--dur-fast', 150));
      } else {
        gone();
      }
      toTop();
    }

    function growBack() {
      if (view !== 'browse') return;
      if (browse.hidden && moves(browse)) browse.classList.add('is-off');
      browse.hidden = false;
      void browse.offsetWidth;
      browse.classList.remove('is-off');
    }

    function toTop() {
      if (window.scrollY) window.scrollTo({ left: 0, top: 0, behavior: 'instant' });
    }

    var LEAVE_MS = 140;
    var leftUntil = 0; // when what the results held has faded

    /* What the results hold fades out where it stood, before what replaces it comes in. Answers
       whether it does. */
    function leave() {
      if (!live) return false;
      unplaceAsk();
      var node = live.node;
      live = null;
      sayList();
      if (!moves(node) || !node.getClientRects().length) { node.remove(); return false; }
      var at = node.getBoundingClientRect();
      holdStill(node);
      var shown = parseFloat(getComputedStyle(node).opacity);
      node.remove();
      node.classList.add('is-leaving');
      page.appendChild(ghost(node, at, page.getBoundingClientRect()));
      fadeAway(node, shown >= 0 ? shown : 1, LEAVE_MS, false);
      leftUntil = Date.now() + LEAVE_MS;
      // The page can move under it, as the results' going scrolls it or the rows' banner, which
      // stands under the bar, comes back: it stays where it was on the screen.
      var frames = 0;
      (function pin() {
        if (!node.parentNode || frames++ > 12) return;
        var now = page.getBoundingClientRect();
        node.style.left = at.left - now.left + 'px';
        node.style.top = at.top - now.top + 'px';
        window.requestAnimationFrame(pin);
      })();
      return true;
    }

    function hold(kind, name, node) {
      if (live && live.kind === kind && !node) return false;
      leave();
      live = { kind: kind, node: node || el('div', 'results-page results-page--' + kind) };
      results.setAttribute('aria-label', name);
      results.appendChild(live.node);
      return true;
    }

    /* ── Ask AI ── */

    function heldPage() { return [ordinary, live && live.node]; }

    /* As core.flip, of those of *nodes* that show. */
    function flip(nodes) {
      nodes = nodes.filter(function (n) { return n && n.getClientRects().length; });
      return nodes.length && moves(nodes[0]) ? core.flip(nodes) : function () {};
    }

    /* *change* makes what is asked taller or shorter: what stands below glides after it. */
    function around(change, nodes) {
      // Within the results, what follows the answer's place moves as its height does.
      var under = asking && live && live.kind === 'results' && live.node.contains(asking.host) ? [live.lead, live.dl, live.body, live.askHost] : [];
      var move = flip(heldPage().concat(under, nodes || []));
      change();
      quietWhileAsked();
      move();
    }

    function askShown() { return !!asking && !!asking.item && !asking.host.hidden; }

    /* While the AI looks, nothing is said of no title having the words: it may yet find some. Under
       an answer, the titles that only have the words are said to be that. */
    function quietWhileAsked() {
      var shown = askShown();
      var item = shown ? asking.item : null;
      // Or about to: a wish waiting for the person to pause.
      var looking = !!item && (item.state === 'thinking' || (item.state === 'new' && ai.autoOk() && !item.halted && !!asking.host.querySelector('.ask__grid')));
      var none = !!live && live.kind === 'none';
      if (none) live.node.hidden = looking;
      // Under an answer full of titles, a note that none has the words reads as nothing found.
      var note = none ? live.node.querySelector('.results-none--name') : null;
      if (note) note.hidden = !!item && item.state === 'answer' && !!item.shown && item.shown.owned.length + item.shown.others.length > 0;
      if (ordinary) ordinary.hidden = !shown || !live || live.kind !== 'results';
      foldHeads();
    }

    /* Under the line over the titles that only have the words, one group of them is named by that
       line, with its count, and has no heading of its own. */
    function foldHeads() {
      if (!ordinary || !live || live.kind !== 'results') return;
      var heads = core.toArray(live.body.querySelectorAll('.results-group__head'));
      var one = !ordinary.hidden && heads.length === 1;
      heads.forEach(function (h) { h.hidden = one; });
      ordinary.querySelector('.ordinary__count').textContent = one ? heads[0].querySelector('.results-group__count').textContent : '';
    }

    function askPlace() {
      var host = el('section', 'ask');
      host.setAttribute('aria-label', 'AI answer');
      ordinary = el('div', 'ordinary');
      ordinary.appendChild(el('h2', 'ordinary__title', 'Matching your words'));
      ordinary.appendChild(el('span', 'ordinary__count'));
      ordinary.hidden = true;
      results.insertBefore(ordinary, results.firstChild);
      results.insertBefore(host, ordinary);
      asking = ai.view(host, {
        admin: data.is_admin === true,
        ask: fillAsk,
        plain: fill,
        stopped: function () { ai.keep({ q: null }); },
        acted: function () { record(input.value.trim()); },
        drawn: syncPill,
        around: around
      });
    }

    /* The AI's answer and the line over the titles that only have the words stand in that order
       over those titles: under the filter and the pills, under the best match too where it is the
       title the words name in full, or over what stands in the results' place. */
    function placeAsk() {
      if (!asking) return;
      var main = live && live.kind === 'results' ? live : null;
      var parent = main ? main.node : results;
      var at = main ? (main.named ? main.dl : main.lead) : (live && live.node.parentNode === results ? live.node : null);
      [ordinary, asking.host].forEach(function (n) {
        if (n.parentNode !== parent || n.nextSibling !== at) parent.insertBefore(n, at);
        at = n;
      });
    }

    /* Out of what the results hold, before it goes: a question goes on through it. */
    function unplaceAsk() {
      if (!asking || !live || !live.node.contains(asking.host)) return;
      [asking.host, ordinary].forEach(function (n) { results.insertBefore(n, live.node); });
    }

    function hideAsk() {
      if (asking && asking.item) asking.hide();
    }

    /* The title whose name is all that is typed, or else the one its name and year ask for, among
       those the search found: { ref, title, ... }. */
    function bare(text) { return folded(String(text || '').replace(/^\s*the\s+/i, '')); }

    function topTitle(q) {
      var typed = bare(q);
      var found = titles(current).filter(function (t) { return t.ref; });
      return (typed && found.filter(function (t) { return bare(t.title) === typed; })[0]) ||
        (ai && found.filter(function (t) { return ai.ofYear(q, t) === 2; })[0]) ||
        (ai && found.filter(function (t) { return ai.ofYear(q, t); })[0]) || null;
    }

    /* Whether *q* is a title the search found, whole, begun or with its year: no wish then, without a strong cue. */
    function isTitle(q) {
      return !!ai && ai.titled(q, titles(current).filter(function (t) { return t.ref; }));
    }

    /* The field itself says what the AI does with what is typed: a wish is asked ("Ask AI ↵",
       then "Thinking"), a title may be asked for ("Ask AI"), and an answer needs no pill. Where
       there is no AI it never shows. */
    var aiMark = byId('watch-search-ai');
    var aiMode = byId('watch-search-mode');
    var aiWords = aiMark && aiMark.querySelector('span');
    var aiStars = aiMark && ai && aiMark.querySelector('.ico');
    if (aiStars) aiStars.replaceWith(core.sparkle());
    var pillAs = ''; // wish, plain, thinking, done or ''

    function pillState() {
      var q = input.value.trim();
      if (!ai || !aiMark || tokened || !q || !ai.available()) return '';
      var item = ai.question('ask', q);
      if (item.state === 'thinking') return 'thinking';
      if (item.state === 'answer' || item.state === 'nothing') return 'done';
      // None left today: there is nothing to ask with.
      if (ai.state().left === 0) return '';
      if (ai.fits(q, isTitle(q))) return 'wish';
      return ai.canAsk(q) ? 'plain' : '';
    }

    function syncPill() {
      var to = pillState();
      if (to === pillAs || !aiMark) return;
      pillAs = to;
      var on = to === 'wish' || to === 'plain' || to === 'thinking';
      box.classList.toggle('is-ai', on && to !== 'plain' || to === 'done');
      box.classList.toggle('is-ai-plain', to === 'plain');
      box.classList.toggle('is-thinking', to === 'thinking');
      aiMark.classList.toggle('is-thinking', to === 'thinking');
      aiMark.classList.toggle('is-twinkle', to === 'wish');
      aiMark.tabIndex = on ? 0 : -1;
      aiMark.setAttribute('aria-hidden', on ? 'false' : 'true');
      if (aiWords) aiWords.textContent = to === 'thinking' ? 'Thinking' : 'Ask AI';
      // A phone shows its sparkle alone.
      aiMark.setAttribute('aria-label', to === 'thinking' ? 'AI is thinking' : 'Ask AI');
      if (to === 'wish') input.setAttribute('aria-describedby', 'watch-search-ai-hint');
      else input.removeAttribute('aria-describedby');
      if (aiMode) aiMode.textContent = to === 'wish' || to === 'thinking' ? (ai.pausedUntil() ? 'AI answers are paused until ' + ai.pausedUntil() : ai.autoOk() ? 'AI search: AI answers once you pause, or press Return' : 'AI search: Return asks AI for titles that fit') : '';
    }

    /* Return, the pill or the row that asks. *any*: whatever is typed, wish or not. */
    function askTyped(any) {
      clearTimeout(timer);
      run();
      var q = input.value.trim();
      record(q);
      // A year at the end may be a title's own: only the search's answer says, so Return waits for it.
      if (ai && !any && ai.yeared(q) && !settledOn(q)) returned = q;
      else if (ai && (any ? ai.canAsk(q) : ai.fits(q, isTitle(q)))) askNow(q);
      // The keyboard on a phone covers the results.
      if (core.coarsePointer()) input.blur();
    }

    if (aiMark) {
      aiMark.addEventListener('click', function () { if (pillAs === 'wish' || pillAs === 'plain') askTyped(true); });
      // The AI is known only once its state is in.
      document.addEventListener('mm:search-assist', function () {
        syncPill();
        if (view === 'results' && input.value.trim()) offerAsk(input.value.trim());
      });
    }
    // A wish paused on before the AI was known.
    if (ai) document.addEventListener('mm:search-assist', function () { autoAsk(); });

    /* A wish shows the place of its answer, or what came of asking, while the search answers below. */
    function offerAsk(q) {
      if (!ai) return;
      var exact = isTitle(q);
      var item = questionOf(q);
      syncPill();
      if (tokened || (item.state === 'new' && !ai.shaped(q, exact))) { hideAsk(); return; }
      if (!asking) askPlace();
      asking.row(q, exact);
      placeAsk();
      quietWhileAsked();
    }

    /* The question of *q*. Not asked yet, it names the top match as the title the person likes. */
    function questionOf(q) {
      var item = ai.question('ask', q);
      if (!item.like && /^(new|refused)$/.test(item.state)) item.top = topTitle(q);
      return item;
    }

    function askNow(q) {
      var item = questionOf(q);
      if (item.state !== 'new' && item.state !== 'refused') return;
      ai.keep({ q: item.value, auto: false });
      ai.start(item);
      offerAsk(q);
    }

    /* Asked by the page, not the person: the server refuses it where they switched it off or few answers are left. */
    function askOnItsOwn(q, item) {
      ai.keep({ q: item.value, auto: true });
      ai.start(item, '', null, true);
      offerAsk(q);
    }

    /* Asked on its own: a wish, once the person has paused on it and the search for it is in, so
       a title it names in full is known. Once, and never again after they stopped it. */
    var AUTO_MS = 700;
    var autoTimer = null;
    var paused = ''; // what the person paused on
    var returned = ''; // what Return was pressed on before its search was in

    function settledOn(q) {
      var c = current && current.q === q ? current : null;
      return !!c && [c.lib, c.tmdb, c.cat].every(function (part) { return !part || part.state !== 'loading'; });
    }

    function autoAsk() {
      var q = input.value.trim();
      if (!ai || tokened || !q || view !== 'results' || !settledOn(q)) return;
      if (returned === q) {
        returned = '';
        if (ai.fits(q, isTitle(q))) askNow(q);
      }
      if (paused !== q || !ai.autoOk()) return;
      var it = ai.intent(q, isTitle(q));
      var item = questionOf(q);
      if (!it.wish || !it.ready || item.state !== 'new' || item.halted) return;
      askOnItsOwn(q, item);
    }

    /* *now*: what is in the field was put there whole, as by a press, and is not typed on. */
    function pauseOn(q, now) {
      clearTimeout(autoTimer);
      returned = '';
      paused = now ? q : '';
      // Before the AI is known too: it may be by the time the person has paused.
      if (q && !now && ai) autoTimer = setTimeout(function () { paused = input.value.trim(); autoAsk(); }, AUTO_MS);
    }

    function fillAsk(text) {
      if (!ai.canAsk(text)) { fill(text); return; }
      input.value = text;
      input.focus({ preventScroll: true });
      typed(true);
      record(text);
      askNow(text);
      if (core.coarsePointer()) input.blur();
      toTop();
    }

    /* The question that was on the page when it was left. */
    function askAgain() {
      var q = input.value.trim();
      if (!q || tokened || !ai || view !== 'results') return;
      offerAsk(q);
      var held = ai.kept();
      var item = questionOf(q);
      if (!ai.canAsk(q) || held.q !== item.value) return;
      // Asked on its own, it is again only as it would be now.
      if (!held.auto) askNow(q);
      else if (ai.autoOk() && item.state === 'new' && !item.halted) askOnItsOwn(q, item);
    }

    /* A search the person meant: one pressed, entered or followed to a title. */
    function record(q) {
      if (!ai || !q || q === recorded) return;
      recorded = q;
      ai.record(q);
    }

    /* The words of *text* at their starts, each led by a space, to find one where a word begins. */
    function wordStarts(text) {
      return ' ' + String(text || '').toLowerCase().normalize('NFKD').replace(/\p{M}/gu, '')
        .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
    }

    /* What a press on a title keeps of *q*: the title's name, when *q* was the start of a word of it. */
    function pickedAs(q, node) {
      var link = node.closest('[data-title-ref]');
      var card = node.closest('.watch-card');
      var best = node.closest('.results-top');
      var shown = card ? card.querySelector('.watch-card__title') : best && best.querySelector('.results-top__title');
      var name = ((link && link.getAttribute('data-title')) || (shown && shown.textContent) || '').trim();
      return name && wordStarts(name).indexOf(wordStarts(q)) > -1 ? name : q;
    }

    /* ── Titles like one ── */

    function likeFace(poster) {
      var node = el('span', 'watch-face watch-face--art');
      node.setAttribute('aria-hidden', 'true');
      var src = safePath(poster);
      if (src) {
        var img = node.appendChild(el('img'));
        img.src = src;
        img.alt = '';
        img.decoding = 'async';
        img.setAttribute('data-broken-on-error', '');
      }
      // Seen only where there is no poster, or it does not load.
      node.appendChild(MM.dom.icon('i-sparkles'));
      return node;
    }

    /* *asked*: it is asked at once, else offered. */
    function showLike(ref, name, poster, asked) {
      var node = el('div', 'results-page results-page--like');
      var host = node.appendChild(el('section', 'ask'));
      host.setAttribute('aria-label', 'More like ' + name);
      var place = ai.view(host, {
        admin: data.is_admin === true,
        ask: fillAsk,
        stopped: function () { ai.keepLike({ ref: ref, name: name, poster: poster, asked: false }); },
        around: function (change, nodes) {
          var move = flip(nodes || []);
          change();
          move();
        }
      });
      window.MMWatch.search.stage.open(node, 'More like ' + name, { icon: likeFace(poster), name: 'Like ' + name });
      var item = ai.question('like', ref, name);
      ai.keepLike({ ref: ref, name: name, poster: poster, asked: asked });
      address.retitle(); // the tab names the title now that it is kept
      if (asked && (item.state === 'new' || item.state === 'refused')) ai.start(item);
      place.show(item);
      var head = host.querySelector('.ask__row');
      if (head) head.focus({ preventScroll: true });
    }

    function canLike(ref) { return !!ai && ai.available() && LIKE_RE.test(ref || ''); }

    /* Titles like *ref*, a page of their own; *name* and *poster* are the title's. */
    function like(ref, name, poster) {
      if (!canLike(ref)) return;
      address.push('like', address.url(Object.assign({}, PAGE_PARAMS, { q: null, like: ref }), ''));
      showLike(ref, name, poster || '', true);
    }

    /* ── Results: the filter, the category pills, the best match and the people, what is
       downloading, then the two groups ── */

    var TYPES = [['all', 'All'], ['movie', 'Movies'], ['tv', 'TV']];
    var ACROSS_PX = 240; // Up and Down never jump to something further than this to the side
    var previews = new Map(); // ref -> the best match's latest preview, drawn until a newer one is in
    var questions = new Map(); // ref -> the last question asked about it: only its answer counts
    var telling = false; // a change of state this module is announcing

    function holdResults() {
      if (!hold('results', 'Search results')) return;
      var n = live.node;
      live.filterHost = n.appendChild(el('div', 'results-filter'));
      live.filterHost.hidden = true;
      live.pills = n.appendChild(el('div', 'watch-suggestions'));
      live.pills.setAttribute('id', 'watch-suggestions');
      live.pills.setAttribute('role', 'listbox');
      live.pills.setAttribute('aria-label', 'Suggestions');
      live.pills.hidden = true;
      live.lead = n.appendChild(el('div', 'results-lead'));
      live.lead.hidden = true;
      live.top = live.lead.appendChild(el('div', 'results-lead__panel'));
      live.who = live.lead.appendChild(el('div', 'results-people'));
      live.who.hidden = true;
      live.dl = n.appendChild(el('div', 'results-downloads'));
      live.body = n.appendChild(el('div', 'results-body'));
      live.extra = live.body.appendChild(el('div', 'results-extra'));
      live.askHost = n.appendChild(el('div', 'results-askrow'));
      // Copies of a group that goes fade from here, which outlives the group.
      live.gone = n.appendChild(el('div', 'results-ghosts'));
      live.gone.setAttribute('aria-hidden', 'true');
      live.gone.inert = true;
      live.groups = {};
      live.panel = null;
      live.seg = null;
      live.model = null;
      live.c = null;
      live.q = null;
      live.filter = 'all';
      live.open = {};
      live.named = false;
      live.settled = false;
      live.drawn = false; // whether it shows an answer
    }

    function suggestion(key, kind, o) {
      return {
        key: key,
        make: function () {
          var b = option(el('button', 'watch-suggestion watch-suggestion--' + kind), key);
          b.type = 'button';
          var pic = el('span', 'watch-suggestion__pic');
          pic.appendChild(o.pic());
          b.appendChild(pic);
          var text = el('span', 'watch-suggestion__text');
          text.appendChild(el('b'));
          text.appendChild(el('small'));
          b.appendChild(text);
          b.addEventListener('click', function () { b.act(b); });
          return b;
        },
        update: function (b) {
          b.act = o.act;
          b.querySelector('.watch-suggestion__text b').replaceWith(marked(o.name, o.typed));
          b.querySelector('.watch-suggestion__text small').textContent = o.sub;
        }
      };
    }

    function genreSuggestion(genre, asked, sort, typed) {
      var type = genre.types.indexOf(asked.type) > -1 ? asked.type : '';
      var facts = { type: type, sort: sort, decade: asked.decade };
      return suggestion('c-' + genre.id + (sort === asked.sort ? '' : '-' + sort), 'category', {
        name: genre.name + (type === 'movie' ? ' movies' : type === 'tv' ? ' shows' : ''),
        sub: ['Category', explore.sortName(sort)].concat(asked.decade || []).join(' · '),
        typed: typed,
        pic: function () {
          var tag = el('span', 'watch-suggestion__tag');
          tag.appendChild(explore.icon(genre.id));
          return tag;
        },
        act: function (b) { explore.openGenre(genre.id, facts, b.querySelector('b')); }
      });
    }

    /* The people *q* names. */
    function peopleFor(q, c) {
      var typed = q.toLowerCase();
      var who = [];
      if (typed.length > 1) {
        people.forEach(function (p) { if (begins(p.name, typed)) who.push(p); });
        // The server's own answer may match more than the start of a name.
        if (c && c.tmdb.state === 'ok') {
          who = c.tmdb.people.concat(who.filter(function (p) {
            return !c.tmdb.people.some(function (o) { return o.person_id === p.person_id; });
          }));
        }
      }
      return canExplore() ? who.slice(0, 3) : [];
    }

    /* The categories *q* names, with their other orders and who is often in them. */
    function pillsFor(q, c) {
      var asked = canExplore() ? explore.parse(q) : { genres: [], words: '' };
      var cats = asked.genres.slice(0, 2);
      var list = cats.map(function (genre) { return genreSuggestion(genre, asked, asked.sort, asked.words); });
      if (cats.length === 1 && !peopleFor(q, c).length) {
        ['top_rated', 'newest'].forEach(function (sort) {
          if (sort !== asked.sort) list.push(genreSuggestion(cats[0], asked, sort, ''));
        });
        (cats[0].actors || []).slice(0, 3).forEach(function (p) {
          list.push(suggestion('p-' + p.person_id, 'person', {
            name: p.name, sub: 'In ' + p.titles + ' ' + lower(cats[0].name) + ' titles', typed: '',
            pic: function () { return face(p.profile_url, p.name); },
            act: function (b) { explore.openPerson(p, b.querySelector('.watch-face')); }
          }));
        });
      }
      return list;
    }

    /* What is typed is no wish, yet the AI may be asked for it: a pill after the groups says so. */
    function askable(q) {
      return !!ai && !tokened && ai.canAsk(q) && !ai.fits(q, isTitle(q)) && ai.question('ask', q).state === 'new';
    }

    function drawAskOffer(q) {
      var on = askable(q);
      var held = live.askHost.firstElementChild;
      if (held && (!on || held.getAttribute('data-q') !== q)) {
        held.remove();
        held = null;
      }
      if (!on || held) return;
      var b = el('button', 'results-ask');
      b.type = 'button';
      b.setAttribute('data-q', q);
      b.appendChild(MM.dom.icon('i-sparkles'));
      b.appendChild(el('span', '', 'Not what you meant? Ask AI about “' + q + '”'));
      b.addEventListener('click', function () {
        pick(null);
        askTyped(true);
        if (live && live.kind === 'results') redraw();
      });
      live.askHost.appendChild(b);
    }

    /* The titles known while *c* runs: its own and those of the search before. */
    function titles(c) {
      var all = [];
      [c, last].forEach(function (s) {
        if (!s) return;
        [s.lib, s.tmdb].forEach(function (part) { if (part) all = all.concat(part.held || [], part.items || []); });
      });
      return all;
    }

    /* What is downloading with *q* in its name, as the page knows it already: nobody is asked. */
    function downloadsFor(q) {
      var state = downloads && window.MM.downloading.last();
      var typed = folded(q);
      return state && typed ? state.items.filter(function (item) { return folded(item.title).indexOf(typed) !== -1; }) : [];
    }

    function downloadRows(list) {
      return [].concat.apply([], downloads.sections(list).map(function (s) {
        return [headRow('dl-' + s.key, s.title, s.items.length)].concat(titleRows(s.items));
      }));
    }

    function titleRows(list) {
      return list.map(function (item) {
        var ref = downloads.ref(item);
        var poster = downloads.picture(item.poster_url);
        var scores = core.scores(item);
        return {
          key: 'dl-' + item.key,
          sig: JSON.stringify([item.title, ref, downloads.href(item), poster, scores ? scores.textContent : '']),
          make: function () {
            var link = el('a', 'results-dl');
            link.setAttribute('href', downloads.href(item));
            if (ref) {
              link.setAttribute('data-title-ref', ref);
              link.setAttribute('data-title', item.title);
              link.setAttribute('data-kind', item.kind === 'movie' ? 'movie' : 'show');
            }
            link.appendChild(small(poster, item));
            var text = link.appendChild(el('span', 'results-dl__text'));
            if (scores) text.appendChild(scores);
            text.appendChild(el('b', null, item.title));
            text.appendChild(el('small'));
            return link;
          },
          update: function (node) { node.querySelector('small').textContent = downloads.line(item); }
        };
      });
    }

    /* ── Which title is the best match ── */

    function typeOf(item) {
      if (item.kind === 'movie' || item.kind === 'show') return item.kind;
      return /^(tmdb-)?movie-/.test(item.ref || '') ? 'movie' : 'show';
    }

    function ofType(list, filter) {
      if (filter === 'all') return list;
      var want = filter === 'tv' ? 'show' : 'movie';
      return list.filter(function (x) { return typeOf(x.item) === want; });
    }

    /* The whole name typed, the library's first; then name and year; else the library's first,
       else TMDB's. Never one Watch cannot open, and none where the words name only a category. */
    function chooseLead(q, libs, outs) {
      function openable(x) { return !!x.item.ref && !x.item.admin; }
      var lib = libs.filter(openable);
      var out = outs.filter(openable);
      var all = lib.concat(out);
      var typed = bare(q);
      var exact = typed && all.filter(function (x) { return bare(x.item.title) === typed; })[0];
      var year = ai && (all.filter(function (x) { return ai.ofYear(q, x.item) === 2; })[0] ||
        all.filter(function (x) { return ai.ofYear(q, x.item); })[0]);
      if (!exact && !year && canExplore() && explore.parse(q).exact &&
          !all.some(function (x) { return folded(x.item.title).indexOf(folded(q)) !== -1; })) return null;
      return exact || year || lib[0] || out[0] || null;
    }

    /* ── The best match ── */

    function mayDownload(item) { return (data.can_download || {})[typeOf(item)] !== false; }

    function panelButton(tag, className, iconName, text) {
      var b = el(tag, 'btn btn--lg results-top__go ' + className);
      if (tag === 'button') b.type = 'button';
      if (iconName) b.appendChild(MM.dom.icon(iconName));
      b.appendChild(el('span', '', text));
      return b;
    }

    /* Stands where the first button will, while the preview loads. */
    function waiting(lead) {
      if (!lead.own && !mayDownload(lead.item)) return null;
      var b = panelButton('button', 'skel skel--pill', lead.own ? 'i-play' : 'i-download', lead.own ? 'Play' : 'Download');
      b.setAttribute('aria-disabled', 'true');
      return b;
    }

    /* Play, Download, or how the title stands, as the card's preview has it. */
    function primary(panel, d) {
      var asking = window.MMWatch.asking;
      var item = panel.lead.item;
      var stand = asking && asking.stand(d);
      if (!stand || stand.mode === 'none') return null;
      if (stand.mode === 'play') {
        var href = safePath(stand.href);
        if (!href) return null;
        var play = panelButton('a', 'watch-btn--play', 'i-play', stand.text.split(' ')[0]);
        play.setAttribute('href', href);
        return play;
      }
      if (stand.mode !== 'way' && stand.mode !== 'stuck' && !mayDownload(item)) return null;
      var listed = stand.listed && (stand.mode === 'way' || stand.mode === 'stuck');
      if (stand.mode === 'get') {
        var get = panelButton('button', 'watch-btn--play', 'i-download', 'Download');
        if (panel.sending || d.sent) {
          get.setAttribute('aria-busy', 'true');
          get.setAttribute('aria-disabled', 'true');
        }
        get.addEventListener('click', function () { getLead(panel, d, stand, get); });
        return get;
      }
      var go = el(listed ? 'a' : 'button');
      if (listed) go.setAttribute('href', '/?dl=1');
      else go.setAttribute('type', 'button');
      var badge = stand.mode === 'off' ? null : core.stateBadge(
        (d.now.item && d.now.item.state) || item.download_state, stand.pct || item.download_pct, false, item.download_says);
      var words = badge ? badge.textContent.trim() : stand.text;
      asking.dress(go, 'btn--lg results-top__go', stand, words);
      if (badge) {
        var face_ = go.querySelector('.ttl-go__face');
        face_.textContent = '';
        core.toArray(badge.childNodes).forEach(function (n) { face_.appendChild(n); });
      }
      if (!listed) go.setAttribute('aria-disabled', 'true');
      return go;
    }

    function getLead(panel, d, stand, button) {
      var item = panel.lead.item;
      if (panel.sending || d.sent) return;
      panel.sending = true;
      button.setAttribute('aria-busy', 'true');
      button.setAttribute('aria-disabled', 'true');
      window.MMWatch.asking.send(d, stand.seasons).then(function (r) {
        if (!r.asked) return;
        if (!r.setup) {
          telling = true;
          document.dispatchEvent(new CustomEvent('mm:title-changed', {
            detail: { ref: item.ref, download_state: 'queued', download_pct: null, title: d.title, kind: d.kind, year: d.year, tmdb_ref: item.tmdb_ref || item.ref }
          }));
          telling = false;
        }
        return window.MMWatch.asking.read(d).then(null, function () { d.sent = true; });
      }).then(function () {
        panel.sending = false;
        askOver(item.ref);
        repaintPanel(item.ref);
      });
    }

    function detailsLink(lead) {
      var item = lead.item;
      var a = panelButton('a', 'watch-btn--grey results-top__details', null, 'Details');
      a.setAttribute('href', safePath(item.href) || '#title=' + encodeURIComponent(item.ref));
      a.setAttribute('data-title-ref', item.ref);
      a.setAttribute('data-title', item.title);
      a.setAttribute('data-kind', typeOf(item));
      if (lead.own) a.setAttribute('data-in-library', '');
      return a;
    }

    function drawFacts(panel) {
      var item = panel.lead.item;
      var d = previews.get(item.ref);
      var movie = typeOf(item) === 'movie';
      var parts = [movie ? 'Movie' : 'TV'];
      // A library film's answer names its year in the line under its card alone.
      var year = item.year || (/ · (\d{4})$/.exec(item.subtitle || '') || [])[1] || (d && d.year);
      if (year) parts.push(year);
      var n =movie ? (d && d.runtime_min) || item.runtime_min : (d && d.season_count) || item.season_count;
      if (n) parts.push(movie ? dur(n) : core.plural(n, 'season'));
      panel.querySelector('.results-top__facts').textContent = parts.join(' · ');
      var scores = panel.querySelector('.results-top__scores');
      if (!scores.firstChild) {
        var found = core.scores(item) || (d && core.scores(d));
        if (found) scores.appendChild(found);
      }
    }

    function drawActions(panel) {
      var box = panel.querySelector('.results-top__actions');
      var had = document.activeElement && box.contains(document.activeElement)
        ? core.toArray(box.children).indexOf(document.activeElement) : -1;
      var stood = picked ? core.toArray(box.children).indexOf(picked) : -1;
      var ref = panel.lead.item.ref;
      var d = previews.get(ref);
      var first = null;
      if (d) first = primary(panel, d);
      else if (!(live.c && live.c.noPreview.has(ref))) first = waiting(panel.lead);
      box.textContent = '';
      if (first) box.appendChild(first);
      box.appendChild(detailsLink(panel.lead));
      if (had > -1) (box.children[had] || box.lastElementChild).focus({ preventScroll: true });
      if (stood > -1) pickAgain(box, stood);
    }

    /* The arrows stood on a button that was drawn anew: they stand on the one now in its place,
       under the same id, and the page is not scrolled to it. */
    function pickAgain(box, at) {
      var node = box.children[at] || box.lastElementChild;
      node.id = picked.id;
      pick(node, true);
    }

    function repaintPanel(ref) {
      if (!live || live.kind !== 'results' || !live.panel || live.panel.lead.item.ref !== ref) return;
      drawFacts(live.panel);
      drawActions(live.panel);
    }

    /* One question a settled search, never while typing: it counts against what a person may
       ask in a minute. The answer is for its ref, so the picture and what Play plays cannot differ. */
    function askPreview() {
      var c = current;
      if (!live || !live.panel || !c || c !== live.c || !settledOn(c.q)) return;
      var ref = live.panel.lead.item.ref;
      var before = questions.get(ref);
      if ((before && before.by === c) || c.noPreview.has(ref)) return;
      fetchPreview(c, ref);
    }

    function fetchPreview(c, ref) {
      var question = { by: c, waiting: true };
      questions.set(ref, question);
      MM.api.get('/api/watch/preview/' + encodeURIComponent(ref)).then(function (d) {
        if (questions.get(ref) !== question) return;
        question.waiting = false;
        d.coming = comingOf(ref);
        previews.set(ref, d);
        repaintPanel(ref);
      }, function () {
        if (questions.get(ref) !== question) return;
        question.waiting = false;
        // Drawn from before an admin's change, it is not to be trusted without a newer one.
        if ((previews.get(ref) || {}).old) previews.delete(ref);
        c.noPreview.add(ref);
        repaintPanel(ref);
      });
    }

    /* How the downloads poll has the title of *ref*, '' where it has none of it. */
    function comingOf(ref) {
      var state = downloads && window.MM.downloading.last();
      return ((state && state.items) || []).filter(function (item) { return item.ref === ref || item.tmdb_ref === ref; })
        .map(function (item) { return item.state + ' ' + item.percent; }).join();
    }

    /* The best match's button says how far its download is: the title is read again once the
       poll has it otherwise, one read at a time. */
    function followDownload() {
      var panel = live && live.kind === 'results' && live.panel;
      if (!panel) return;
      var ref = panel.lead.item.ref;
      var d = previews.get(ref);
      if (!d || !d.now || d.reading) return;
      var coming = comingOf(ref);
      if (d.coming === coming) return;
      d.coming = coming;
      d.reading = true;
      window.MMWatch.asking.read(d).then(function () {
        d.reading = false;
        repaintPanel(ref);
      }, function () { d.reading = false; });
    }

    /* An answer on its way may tell of the title as it was before a change: ask over it. */
    function askOver(ref) {
      var question = questions.get(ref);
      if (question && question.waiting && current) fetchPreview(current, ref);
    }

    /* What was answered about *refs* no longer holds. */
    function forgetPreviews(refs) {
      refs.forEach(function (ref) {
        previews.delete(ref);
        questions.delete(ref);
        if (current) current.noPreview.delete(ref);
        repaintPanel(ref);
      });
      askPreview();
    }

    function buildPanel(lead) {
      var item = lead.item;
      var panel = el('div', 'results-top');
      panel.setAttribute('data-result-ref', item.ref);
      panel.lead = lead;
      panel.sending = false;
      var url = safePath(item.poster_url);
      if (url) {
        var tint = panel.appendChild(el('img', 'results-top__tint'));
        tint.src = url;
        tint.alt = '';
        tint.setAttribute('aria-hidden', 'true');
        tint.setAttribute('data-broken-on-error', '');
      }
      var art = panel.appendChild(el('a', 'results-top__art'));
      art.setAttribute('href', safePath(item.href) || '#title=' + encodeURIComponent(item.ref));
      // The poster opens what Details does: only that one carries what a title is opened by.
      art.addEventListener('click', function (e) {
        if (e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        panel.querySelector('.results-top__details').click();
      });
      art.setAttribute('tabindex', '-1');
      art.setAttribute('aria-hidden', 'true');
      var poster = art.appendChild(core.posterBox(item));
      if (url) {
        var img = poster.appendChild(el('img'));
        core.cardPoster(img, url);
        img.alt = '';
        img.decoding = 'async';
        img.setAttribute('data-broken-on-error', '');
      }
      var words = panel.appendChild(el('div', 'results-top__words'));
      words.appendChild(el('p', 'results-top__label', 'Top match · ' + (lead.own ? 'in your library' : 'not in your library')));
      words.appendChild(el('h2', 'results-top__title', item.title)).tabIndex = -1;
      words.appendChild(el('p', 'results-top__facts'));
      words.appendChild(el('div', 'results-top__scores'));
      words.appendChild(el('div', 'results-top__actions'));
      drawFacts(panel);
      drawActions(panel);
      return panel;
    }

    function renderPanel(lead, loading) {
      var item = lead && lead.item;
      var key = lead ? JSON.stringify([item.ref, item.title, item.year, item.poster_url, lead.own, item.rt, item.imdb, item.rating])
        : loading ? 'skel' : '';
      if (live.top.getAttribute('data-lead') !== key) {
        var had = !!document.activeElement && live.top.contains(document.activeElement);
        var was = live.panel;
        var stood = picked && was && item && was.lead.item.ref === item.ref
          ? core.toArray(was.querySelector('.results-top__actions').children).indexOf(picked) : -1;
        live.top.setAttribute('data-lead', key);
        live.top.textContent = '';
        live.panel = null;
        if (lead) live.panel = live.top.appendChild(buildPanel(lead));
        else if (loading) live.top.appendChild(el('span', 'skel results-top__skel')).setAttribute('aria-hidden', 'true');
        if (had && live.panel) live.panel.querySelector('.results-top__details').focus({ preventScroll: true });
        if (stood > -1) pickAgain(live.panel.querySelector('.results-top__actions'), stood);
      } else if (live.panel) {
        live.panel.lead = lead;
        drawFacts(live.panel);
        drawActions(live.panel);
      }
      askPreview();
    }

    document.addEventListener('mm:title-changed', function (e) {
      if (telling || !live || live.kind !== 'results' || !live.panel) return;
      var ref = live.panel.lead.item.ref;
      if (e.detail.ref !== ref && e.detail.tmdb_ref !== ref) return;
      askOver(ref);
      var d = previews.get(ref);
      if (d && d.now) window.MMWatch.asking.read(d).then(function () { repaintPanel(ref); }, function () {});
    });

    document.addEventListener('mm:watch-marked', function (e) { forgetPreviews(e.detail.refs); });
    // An admin's change names no ref: what the panel shows stays drawn and is asked about again.
    document.addEventListener('mm:watch-admin', function (e) {
      if (e.detail.phase !== 'done') return;
      var shown = live && live.kind === 'results' && live.panel ? live.panel.lead.item.ref : null;
      forgetPreviews(Array.from(questions.keys()).filter(function (ref) { return ref !== shown; }));
      if (!shown) return;
      if (previews.has(shown)) previews.get(shown).old = true;
      questions.delete(shown);
      if (current) current.noPreview.delete(shown);
      askPreview();
    });

    /* ── The people ── */

    function renderPeople(who, alone) {
      live.who.hidden = !who.length;
      live.who.classList.toggle('is-alone', alone);
      var key = JSON.stringify(who.map(function (p) { return [p.person_id, p.job, p.known_for, p.profile_url]; }));
      if (live.who.getAttribute('data-people') === key) return;
      var had = document.activeElement && live.who.contains(document.activeElement) && document.activeElement.getAttribute('data-person');
      live.who.setAttribute('data-people', key);
      live.who.textContent = '';
      if (!who.length) return;
      live.who.appendChild(el('h2', 'results-people__title', 'People'));
      who.forEach(function (p) {
        var b = live.who.appendChild(el('button', 'results-person'));
        b.type = 'button';
        b.setAttribute('data-person', p.person_id);
        var photo = b.appendChild(face(p.profile_url, p.name));
        var text = b.appendChild(el('span', 'results-person__text'));
        text.appendChild(el('b', '', p.name));
        text.appendChild(el('small', '', [p.job, (p.known_for || []).slice(0, 2).join(', ')].filter(Boolean).join(' · ')));
        b.addEventListener('click', function () { explore.openPerson(p, photo); });
        if (String(p.person_id) === had) b.focus({ preventScroll: true });
      });
    }

    /* ── The filter ── */

    function drawFilter(counts) {
      live.filterHost.hidden = !counts;
      if (!counts) {
        live.filterHost.textContent = '';
        live.seg = null;
        return;
      }
      if (!live.seg || live.seg.current !== live.filter) {
        live.filterHost.textContent = '';
        live.seg = explore.segments('Type', TYPES, live.filter, function (v) {
          live.filter = live.seg.current = v;
          redraw();
          toTop();
        });
        live.seg.current = live.filter;
        live.filterHost.appendChild(live.seg);
      }
      core.toArray(live.seg.querySelectorAll('.explore-seg__item')).forEach(function (b) {
        var label = b.querySelector('.explore-seg__label');
        var mark = label.querySelector('.results-filter__count');
        if (!mark) mark = label.appendChild(el('span', 'results-filter__count'));
        mark.textContent = counts[b.getAttribute('data-value')].toLocaleString('en-GB');
      });
    }

    function noneOfType(q, counts) {
      return { key: 'none-' + live.filter, sig: q + counts.all, make: function () {
        var box = el('div', 'results-empty');
        box.appendChild(el('p', 'watch-results__line', (live.filter === 'tv' ? 'No TV matches “' : 'No movies match “') + q + '”'));
        var all = box.appendChild(el('button', 'btn btn--secondary btn--lg', 'Show all ' + core.plural(counts.all, 'title')));
        all.type = 'button';
        all.addEventListener('click', function () {
          var b = live.seg.querySelector('[data-value="all"]');
          b.click();
          b.focus({ preventScroll: true });
        });
        return box;
      } };
    }

    /* ── The groups ── */

    function makeGroup(key, title) {
      var G = { sec: el('section', 'results-group results-group--' + key), failText: null, fail: null };
      var head = G.sec.appendChild(groupHead(title));
      head.setAttribute('data-results-head', key);
      G.head = head;
      G.title = head.querySelector('.results-group__title');
      G.all = head.appendChild(el('button', 'results-group__all', 'Show all'));
      G.all.type = 'button';
      G.all.hidden = true;
      G.all.addEventListener('click', function () {
        live.open[key] = !live.open[key];
        redraw();
      });
      G.viewport = G.sec.appendChild(el('div', 'watch-row__viewport results-group__row'));
      G.scroller = G.viewport.appendChild(el('div', 'watch-row__scroll results-grid'));
      G.scroller.setAttribute('tabindex', '0');
      G.scroller.setAttribute('role', 'region');
      G.scroller.setAttribute('aria-label', title);
      G.grid = G.sec.appendChild(el('div', 'watch-grid results-grid results-group__grid'));
      G.grid.hidden = true;
      G.scroller.addEventListener('scroll', function () {
        if (G.scroller.scrollLeft + 2 * G.scroller.clientWidth >= G.scroller.scrollWidth) loadMore(live && live.c, null);
      }, { passive: true });
      if (window.MMWatch.rows) window.MMWatch.rows.init(G.viewport);
      // Copies fade from the page, which outlives the group and does not glide with it.
      [G.scroller, G.grid].forEach(function (list) {
        glides.set(list, { nodes: new Map(), leaving: new Map(), ghosts: live.gone });
      });
      live.groups[key] = G;
      return G;
    }

    /* The cards a row has taken out of the Tab order get their stops back in a grid. */
    function restoreStops(grid) {
      core.toArray(grid.querySelectorAll('.watch-card')).forEach(function (card) {
        var link = card.querySelector('.watch-card__link');
        if (link && link.getAttribute('href')) link.removeAttribute('tabindex');
        else if (link) link.tabIndex = 0;
        var tools = card.querySelector('.card-tools');
        core.toArray(tools ? tools.children : []).forEach(function (b, i) {
          if (i) b.setAttribute('tabindex', '-1');
          else b.removeAttribute('tabindex');
        });
      });
    }

    /* *g* is null for a group with no titles, else { title, total, cards, fail }. */
    /* *arrived*: how many of this draw's headings and cards have risen; answers the new number. */
    function renderGroup(key, g, arrived) {
      var G = live.groups[key];
      if (!g) {
        if (G) {
          glide(G.scroller, []);
          glide(G.grid, []);
          G.sec.remove();
          delete live.groups[key];
        }
        return arrived;
      }
      G = G || makeGroup(key, g.title);
      var unheaded = !G.sec.parentNode || G.head.hidden;
      if (!G.sec.parentNode) {
        var tmdb = live.groups.tmdb;
        var after = key === 'lib' && tmdb && tmdb.sec.parentNode ? tmdb.sec : live.extra.nextSibling ? null : live.extra;
        live.body.insertBefore(G.sec, after);
      }
      var open = live.filter !== 'all' || !!live.open[key];
      G.head.hidden = !!g.noHead;
      G.title.textContent = g.title;
      G.scroller.setAttribute('aria-label', g.title);
      setCount(G.head, g.total);
      var from = open ? G.scroller : G.grid;
      var to = open ? G.grid : G.scroller;
      handOver(from, to);
      // A heading that only now shows leads its cards in.
      if (unheaded && !g.noHead && moves(G.head) && near(G.head.getBoundingClientRect())) {
        riseIn(G.head, Math.min(arrived++, 10) * 22);
      }
      arrived = glide(to, g.cards, function () {
        G.viewport.hidden = open;
        G.grid.hidden = !open;
      }, 0, arrived);
      if (open) restoreStops(G.grid);
      if (G.fail && (!g.fail || G.failText !== g.fail.text)) {
        G.fail.remove();
        G.fail = G.failText = null;
      }
      if (g.fail && !G.fail) {
        G.failText = g.fail.text;
        G.fail = G.sec.appendChild(failure(g.fail.text, g.fail.again));
        G.fail.setAttribute('data-results-fail', key);
      }
      G.size = g.total;
      G.shown = g.cards.length;
      measure(key);
      return arrived;
    }

    /* "Show all" is there only when the row holds more than fits; "Show fewer" while it is open. */
    function measure(key) {
      var G = live.groups[key];
      if (!G || !G.sec.parentNode) return;
      if (live.filter !== 'all') {
        G.all.hidden = true;
        return;
      }
      var open = !!live.open[key];
      G.all.textContent = open ? 'Show fewer' : 'Show all';
      G.all.setAttribute('aria-expanded', open ? 'true' : 'false');
      G.all.hidden = !open && !(G.size > G.shown || overflows(G.scroller));
    }

    /* By where the cards are laid out: scrollWidth also counts how far one sliding in still is. */
    function overflows(row) {
      var cards = row.children;
      if (!cards.length) return false;
      var first = cards[0];
      var last = cards[cards.length - 1];
      var pad = getComputedStyle(row);
      var needs = last.offsetLeft + last.offsetWidth - first.offsetLeft + parseFloat(pad.paddingLeft) + parseFloat(pad.paddingRight);
      return needs > row.clientWidth + 1;
    }

    /* More of the library's than the first answer held, a page at a time. */
    function loadMore(c, type) {
      if (!c || c !== current || c.lib.state !== 'ok' || c.busy || c.moreFail || c.done.has(type || 'all')) return;
      var items = c.lib.items || [];
      var offset = type ? items.filter(function (i) { return typeOf(i) === type; }).length : c.lib.paged;
      var total = type ? (c.lib.totals || {})[type] : c.lib.total;
      if (!(offset < total)) return;
      c.busy = true;
      var url = SEARCH_URL + encodeURIComponent(c.find) + (type ? '&type=' + type : '') + '&offset=' + offset;
      MM.api.get(url, { signal: c.ctrl.signal }).then(function (reply) {
        c.busy = false;
        if (current !== c) return;
        var seen = new Set(c.lib.items.map(keyOf));
        var fresh = (reply.items || []).filter(function (i) { return !seen.has(keyOf(i)); });
        // A type is paged by what is held of it, so a page of nothing new would be asked for again.
        // All is paged by what was answered, which goes on past what another type already brought.
        if (!(type ? fresh : reply.items || []).length) c.done.add(type || 'all');
        c.lib.items = c.lib.items.concat(fresh);
        if (!type) c.lib.paged += (reply.items || []).length;
        paint(c);
      }, function (err) {
        c.busy = false;
        if ((err && err.name === 'AbortError') || current !== c) return;
        c.moreFail = { text: MM.api.messageOf(err, SEARCH_FAILED), type: type };
        paint(c);
      });
    }

    function keyOf(item) { return item.ref || item.href || item.key; }

    /* The grid of the library's, near its end on the screen, asks for the next page. */
    function maybeMore() {
      var G = live && live.kind === 'results' && live.groups.lib;
      if (!G || !G.sec.parentNode || (live.filter === 'all' && !live.open.lib)) return;
      if (G.grid.getBoundingClientRect().bottom < window.innerHeight * 2) {
        loadMore(live.c, live.filter === 'all' ? null : live.filter === 'tv' ? 'show' : 'movie');
      }
    }

    /* ── Drawing it ── */

    function redraw() {
      if (live && live.kind === 'results') draw(live.q, live.c, live.model, live.settled);
    }

    /* The suggestions for *q*, and the answer *model* holds, which may be of the words before. */
    function draw(q, c, model, settled) {
      if (q !== live.q) {
        live.filter = 'all';
        live.open = {};
        live.q = q;
      }
      live.model = model;
      live.c = c;
      live.settled = !!settled;
      var at = picked && picked.id;
      var filter = live.filter;
      var m = model || { libs: [], outs: [], outsAll: [], totals: { movie: 0, show: 0 }, extra: [] };
      var libs = ofType(m.libs, filter);
      var outs = ofType(m.outs, filter);
      var all = model && !model.loading;
      // Drawn once the library has answered.
      var lead = all && !model.noLead ? chooseLead(model.q, libs, ofType(model.outsAll, filter)) : null;
      var own = !!lead && m.libs.indexOf(lead) > -1;
      var key = lead ? lead.key : null;
      var shown = lead ? { item: lead.item, own: own } : null;
      var without = function (x) { return x.key !== key; };
      libs = libs.filter(without);
      outs = outs.filter(without);

      var want = filter === 'all' ? null : filter === 'tv' ? 'show' : 'movie';
      // As the page knows it now, so it shows as the words are typed.
      var coming = downloadsFor(q).filter(function (item) {
        return (!want || (item.kind === 'movie' ? 'movie' : 'show') === want) && !(lead && downloads.ref(item) === lead.item.ref);
      });
      var libTotal = want ? m.totals[want] : m.totals.movie + m.totals.show;
      var counts = null;
      if (all) {
        counts = {
          movie: m.totals.movie + ofType(m.outsAll, 'movie').length,
          tv: m.totals.show + ofType(m.outsAll, 'tv').length
        };
        counts.all = counts.movie + counts.tv;
        if (!counts.all) counts = null;
      }
      // Looked at before the filter and the panel push them: they glide from here.
      var groups = [live.groups.lib, live.groups.tmdb].filter(Boolean);
      [live.pills, live.dl, live.extra].concat(groups.map(function (G) { return G.scroller; }),
        groups.map(function (G) { return G.grid; })).forEach(note);
      // The answer's place stands under the filter and the pills, so it glides when they come or go.
      var answer = askShown() ? [ordinary, asking.host, live.lead] : [];
      var below = flip(groups.reduce(function (all, G) { return all.concat(G.head, G.fail); }, [live.askHost].concat(answer))
        .filter(function (n) { return n && n.firstChild; }));
      drawFilter(counts);

      renderPanel(shown, !!model && !!model.loading);
      var pills = filter === 'all' ? pillsFor(q, c) : [];
      var who = filter === 'all' ? peopleFor(q, c) : [];
      live.pills.hidden = !pills.length;
      glide(live.pills, pills);
      var alone = !!who.length && !lead && !libs.length && !outs.length && !(model && model.loading);
      renderPeople(who, alone);
      live.lead.hidden = live.top.getAttribute('data-lead') === '' && !who.length;
      live.lead.classList.toggle('has-people', !!who.length && !alone);
      live.lead.classList.toggle('is-alone', alone);

      glide(live.dl, coming.length ? downloadRows(coming) : []);

      var libGroup = null;
      var outGroup = null;
      if (model && model.loading) {
        libGroup = { title: 'In your library', noHead: true, cards: skeletonRows('lib') };
      } else if (model) {
        var libTitle = lead && own ? 'More in your library' : 'In your library';
        if (model.libSkel) libGroup = { title: libTitle, cards: skeletonRows('lib') };
        else if (model.libFail) libGroup = { title: libTitle, fail: model.libFail, cards: cardRows(libs) };
        else if (libs.length || (want && libTotal > (lead && own ? 1 : 0))) {
          // A type none of which was among the first 60 waits for its own page.
          var total = Math.max(libTotal - (lead && own ? 1 : 0), libs.length);
          libGroup = { title: libTitle, total: total, cards: libs.length ? cardRows(libs) : skeletonRows('lib') };
          if (model.moreFail) libGroup.fail = model.moreFail;
        }
        if (model.outSkel) {
          outGroup = { title: outTitle, noHead: !model.outHead, cards: model.outBefore.length ? cardRows(model.outBefore) : skeletonRows('tmdb') };
        } else if (model.outFail) outGroup = { title: outTitle, fail: model.outFail, cards: cardRows(outs) };
        else if (outs.length) outGroup = { title: outTitle, total: outs.length, cards: cardRows(outs) };
      }
      renderGroup('tmdb', outGroup, renderGroup('lib', libGroup, 0));

      var extra = m.extra;
      if (counts && want && !counts[filter]) extra = [noneOfType(q, counts)];
      else if (coming.length) extra = extra.filter(function (x) { return x.key !== NO_TITLE && x.key.indexOf(NOTHING) !== 0; });
      // What says the library has nothing stands above what failed outside it.
      if (model && model.noneFirst) live.body.insertBefore(live.extra, live.body.firstChild);
      else if (live.extra.nextSibling) live.body.appendChild(live.extra);
      glide(live.extra, extra);

      live.named = askShown() && !!lead && (topTitle(q) || {}).ref === lead.item.ref;
      offerAsk(q);
      drawAskOffer(q);
      live.askHost.hidden = !model || !!model.loading || (!!model.outSkel && !model.libs.length && !model.outBefore.length);
      sayList();
      // While the person types they are not read out.
      if (c && !settled && !status.textContent) status.textContent = suggestionCount();
      pick(at ? stops().filter(function (n) { return n.id === at; })[0] || null : null);
      foldHeads();
      below();
      maybeMore();
    }

    /* ── A title deleted from the results ── */

    /* Takes *node*'s title (the best match's panel, or a card of a group) out of what was found,
       and answers where the focus should go, or null. */
    function drop(node) {
      var c = live && live.kind === 'results' ? live.c : null;
      if (!c || c !== current) return null;
      var panel = node.classList.contains('results-top');
      var link = panel ? null : node.querySelector('.watch-card__link');
      var ref = panel ? node.getAttribute('data-result-ref') : link && link.getAttribute('data-title-ref');
      var key = node.getAttribute('data-key') || ref;
      if (!key) return null;
      var beside_ = panel ? null : cardFrom(node, 'nextElementSibling') || cardFrom(node, 'previousElementSibling');
      var next = beside_ && (beside_.getAttribute('data-key') || beside_.querySelector('.watch-card__link').getAttribute('data-title-ref'));
      var items = c.lib.items || [];
      var kept = items.filter(function (i) { return keyOf(i) !== key; });
      if (kept.length < items.length) {
        var type = typeOf(items.filter(function (i) { return keyOf(i) === key; })[0]);
        c.lib.items = kept;
        c.lib.total--;
        c.lib.paged = Math.max(0, c.lib.paged - 1);
        if (c.lib.totals) c.lib.totals[type]--;
      }
      c.dropped.add(key);
      paint(c);
      if (!live || live.kind !== 'results') return null;
      var cards = core.toArray(live.node.querySelectorAll('.watch-card'));
      var to = next && cards.filter(function (card) {
        var at = card.querySelector('.watch-card__link');
        return card.getAttribute('data-key') === next || (at && at.getAttribute('data-title-ref') === next);
      })[0];
      var details = live.panel && live.panel.querySelector('.results-top__details');
      if (to) return core.controlIn(to, '.watch-card__link');
      if (panel && details) return details;
      return cards[0] ? core.controlIn(cards[0], '.watch-card__link') : details || null;
    }

    /* ── The highlight ── */

    function options() {
      var root = sheetOn ? sheet : live && live.kind === 'results' ? live.pills : null;
      // Not one folding away.
      return root ? core.toArray(root.querySelectorAll('.watch-option')).filter(function (n) { return n.getClientRects().length && !n.closest('.is-gone'); }) : [];
    }

    /* What the arrow keys go through: the pills, the best match's buttons, the people, what is
       downloading, the cards and the offer to ask AI, with the AI's picks among them. */
    function stops() {
      if (sheetOn) return options();
      var all = options();
      if (live && live.kind === 'results') {
        all = all.concat(core.toArray(live.top.querySelectorAll('.results-top__actions .btn')),
          core.toArray(live.who.querySelectorAll('.results-person')));
      }
      if (askShown()) {
        all = all.concat(core.toArray(asking.host.querySelectorAll('.ask__grid .watch-card__link')),
          core.toArray(asking.host.querySelectorAll('.refine .chip')));
      }
      if (live && live.kind === 'results') {
        all = all.concat(core.toArray(live.dl.querySelectorAll('.results-dl')),
          core.toArray(live.body.querySelectorAll('.results-grid .watch-card__link')),
          core.toArray(live.askHost.querySelectorAll('.results-ask')));
      }
      return all.filter(shows);
    }

    /* The title whose name is all that was typed, if it is the best match: Return opens it. */
    function exactTitle() {
      var typed = folded(input.value);
      var a = live && live.kind === 'results' && !sheetOn && live.panel && live.panel.querySelector('.results-top__details');
      return typed && a && folded(a.getAttribute('data-title') || '') === typed ? a : null;
    }

    /* Tell the field's readers of the list that shows, if one does. */
    function sayList() {
      var open = options().length > 0;
      input.setAttribute('aria-expanded', open ? 'true' : 'false');
      input.setAttribute('aria-controls', open && !sheetOn ? 'watch-suggestions' : 'watch-sheet');
    }

    function pick(node, still) {
      if (picked && picked !== node) {
        picked.classList.remove('is-picked');
        picked.setAttribute('aria-selected', 'false');
      }
      picked = node;
      if (!node) { input.removeAttribute('aria-activedescendant'); return; }
      if (!node.id) node.id = 'watch-stop-' + (++stopIds);
      node.classList.add('is-picked');
      node.setAttribute('aria-selected', 'true');
      input.setAttribute('aria-activedescendant', node.id);
      if (!still) node.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }

    /* The option beside *from* that way, nearest first; *reach*: how far to the side Up and Down go. */
    function beside(all, from, way, reach) {
      var a = from.getBoundingClientRect();
      var ax = a.left + a.width / 2;
      var ay = a.top + a.height / 2;
      var best = null;
      var least = Infinity;
      all.forEach(function (node) {
        if (node === from) return;
        var r = node.getBoundingClientRect();
        var x = r.left + r.width / 2 - ax;
        var y = r.top + r.height / 2 - ay;
        var across = way === 'ArrowLeft' || way === 'ArrowRight';
        var ok = across ? Math.abs(y) < 20 && (way === 'ArrowLeft' ? x < -8 : x > 8) : way === 'ArrowUp' ? y < -20 : y > 20;
        if (!across && reach && Math.abs(x) > reach) ok = false;
        var far = across ? Math.abs(x) : Math.abs(y) * 4 + Math.abs(x);
        if (ok && far < least) {
          best = node;
          least = far;
        }
      });
      return best;
    }

    /* The best match and the people stand side by side but not level. */
    function over(all, from, key) {
      var action = from.closest('.results-top__actions');
      var person = from.classList.contains('results-person');
      var want = key === 'ArrowRight' && action ? '.results-person' : key === 'ArrowLeft' && person ? '.results-top__go' : null;
      return want && all.filter(function (n) { return n.matches(want); })[0];
    }

    /* The first recent search, else the first of the chips and what follows them: never Clear, nor
       the library's rows, which stand before them in the sheet. */
    function firstDown(all) {
      return all.filter(function (n) { return n.closest('.watch-recent') && n.id !== 'watch-option-clear-recent'; })[0] ||
        all.filter(function (n) { return n.closest('.watch-sheet__col--more'); })[0];
    }

    function sideBySide() {
      var columns = sheet.querySelectorAll('.watch-sheet__col');
      return columns.length > 1 && columns[0].getBoundingClientRect().left !== columns[1].getBoundingClientRect().left;
    }

    /* Whether the key moved the highlight. */
    function step(key) {
      var all = stops();
      if (!all.length) return false;
      if (picked && !shows(picked)) pick(null);
      var across = key === 'ArrowLeft' || key === 'ArrowRight';
      var down = key === 'ArrowDown';
      if (!picked) {
        if (across) return false;
        pick(down ? (sheetOn && firstDown(all)) || all[0] : all[all.length - 1]);
        return true;
      }
      if (sheetOn) {
        // Up and Down keep to their column: the other is reached from it only where it stands under or over it.
        var column = picked.closest('.watch-sheet__col');
        var own = across ? [] : all.filter(function (n) { return n.closest('.watch-sheet__col') === column; });
        var there = beside(own, picked, key) || (!across && sideBySide() ? null : beside(all, picked, key));
        if (there || key === 'ArrowUp') pick(there);
        return true;
      }
      var to = beside(all, picked, key, ACROSS_PX) || over(all, picked, key);
      if (to) pick(to);
      // Up from the first goes back to the field.
      else if (key === 'ArrowUp' && !beside(all, picked, key)) pick(null);
      return true;
    }

    /* ── Results ── */

    function stop() {
      clearTimeout(timer);
      if (current) current.ctrl.abort();
      current = null;
      setPending(false);
      if (live && live.kind === 'results') live.node.removeAttribute('aria-busy');
    }

    /* *lone*: no suggestion stands beside it, so it says what to try. */
    function nothing(q, lone) {
      var box = el('div', 'results-empty');
      var lens = explore.drawing(LENS, 'watch-line results-empty__lens');
      box.appendChild(lens);
      box.appendChild(el('p', 'watch-results__line', (lone ? 'No matches for “' : 'No title matches “') + q + '”'));
      if (!lone) return box;
      box.appendChild(el('p', 'watch-results__hint', 'Check the spelling, or try a shorter title.'));
      if (canExplore()) {
        var row = el('div', 'watch-tries');
        TRIES_EMPTY.forEach(function (text) { row.appendChild(tryButton(text)); });
        box.appendChild(row);
      }
      box.look = function (wait) {
        if (!moves(lens)) return;
        lens.animate([
          { transform: 'none' },
          { transform: 'translateX(-7px) rotate(-12deg)', offset: 0.3 },
          { transform: 'translateX(6px) rotate(9deg)', offset: 0.65 },
          { transform: 'none' }
        ], { duration: 350, delay: 60 + (wait || 0), easing: 'ease-in-out' });
      };
      return box;
    }

    /* Under the line of *box* that says nothing matches *c*, the titles it may be a misspelling
       of, once the person has stopped typing: each a search of its own. */
    function meant(c, box) {
      if (c.tmdb.state !== 'ok' || folded(c.q).replace(/\s/g, '').length < 4) return box;
      if (!c.meant) {
        c.meant = new Promise(function (go) { setTimeout(go, GUESS_MS); }).then(function () {
          if (current !== c) return [];
          return MM.api.get(TMDB_URL + encodeURIComponent(c.q) + '&guess=1', { signal: c.ctrl.signal }).then(function (d) { return d.guesses || []; });
        }).catch(function () { return []; });
      }
      c.meant.then(function (names) {
        if (!names.length || current !== c || !box.isConnected) return;
        var hint = box.querySelector('.watch-results__hint');
        var tries = box.querySelector('.watch-tries');
        if (tries) tries.remove();
        if (!hint) hint = box.insertBefore(el('p', 'watch-results__hint'), box.firstElementChild ? box.firstElementChild.nextSibling : null);
        hint.textContent = 'Did you mean';
        var row = el('div', 'watch-tries');
        names.forEach(function (name) { row.appendChild(tryButton(name)); });
        hint.after(row);
        status.textContent = 'No matches for “' + c.q + '”. Did you mean ' + names.join(', or ') + '?';
      });
      return box;
    }

    /* The results' place for one whole line of *said*: drawn once, after what it replaces has
       faded, so the two never show over each other. Answers how long that waits, or null where
       the same is on the page already. */
    function holdLine(kind, said) {
      if (live && live.kind === kind && live.said === said) return null;
      var wait = leave() ? LEAVE_MS : 0;
      hold(kind, 'Search results');
      live.said = said;
      return wait;
    }

    /* With TMDB not set up, the line below says why nothing outside the library
       was searched. */
    function showNothing(c, notSetUp) {
      var asked = askShown();
      var plainly = asked || unasked();
      var wait = holdLine('none', JSON.stringify([c.q, !!notSetUp, plainly, asked, canExplore(), core.coarsePointer()]));
      if (wait === null) {
        quietWhileAsked();
        return;
      }
      if (plainly) {
        live.node.appendChild(el('p', 'results-none results-none--name', 'No title has these words in its name.'));
        if (!asked) {
          var how = el('p', 'results-none results-none--ai');
          how.appendChild(MM.dom.icon('i-sparkles'));
          how.appendChild(document.createTextNode(core.coarsePointer() ? 'Tap Ask AI, or Search, for titles that fit.' : 'Press Return to ask AI for titles that fit.'));
          live.node.appendChild(how);
        }
        if (notSetUp) live.node.appendChild(hint(data));
        meant(c, live.node);
        quietWhileAsked();
        rise(live.node, wait);
        // While the AI looks or has answered, its own line is the one read out.
        if (!(asked && /^(thinking|answer)$/.test(asking.item.state))) status.textContent = ['No matches for “' + c.q + '”', askHint()].filter(Boolean).join('. ');
        return;
      }
      var block = meant(c, nothing(c.q, true));
      live.node.appendChild(block);
      if (notSetUp) live.node.appendChild(hint(data));
      rise(live.node, wait);
      block.look(wait);
      status.textContent = 'No matches for “' + c.q + '”';
    }

    /* The whole search failed: one line, one way on that runs all of it again. */
    function showFailed(text) {
      var wait = holdLine('failed', text);
      if (wait === null) return;
      live.node.appendChild(failure(text, function () {
        input.focus({ preventScroll: true });
        run();
      }));
      rise(live.node, wait);
      status.textContent = text;
    }

    /* The two lists as they are shown. What TMDB knows joins the one it belongs
       to; titles of a category that was named in full come after the matches. */
    function gather(c) {
      var gone = c.dropped;
      var here = function (item) { return !gone.has(keyOf(item)) && !(item.library_ref && gone.has(item.library_ref)); };
      var held = (c.tmdb.held || []).filter(here); // what the library's own search did not find
      var found = (c.lib.items || []).filter(here);
      var lib = found.concat(held).map(function (item) { return { item: item, key: keyOf(item), build: item.admin ? buildUnheldCard : libraryCard }; });
      var out = [];
      // The server's count of each type, or where it gives none, of what came.
      var totals = { movie: 0, show: 0 };
      if (c.lib.totals) totals = { movie: c.lib.totals.movie, show: c.lib.totals.show };
      else found.forEach(function (item) { totals[typeOf(item)]++; });
      held.forEach(function (item) { totals[typeOf(item)]++; });
      var seen = new Set(lib.map(function (x) { return x.key; }));
      [c.tmdb.items, c.cat && c.cat.items].forEach(function (items) {
        (items || []).filter(here).forEach(function (item) {
          var key = item.library_ref || item.ref;
          if (seen.has(key) || seen.has(item.ref)) return;
          seen.add(key).add(item.ref);
          if (isHeld(item)) {
            // Found by its category, in the library: its heading says so.
            lib.push({ item: item, key: key, build: function (x) { return buildTmdbCard(x, true); } });
            // One of the library's that matches by name too is among those found and not shown.
            if (!item.in_library || folded(item.title).indexOf(folded(c.q)) === -1) totals[typeOf(item)]++;
          } else out.push({ item: item, key: key, build: buildTmdbCard });
        });
      });
      var both = lib.concat(out);
      toldApart(both.map(function (x) { return x.item; })).forEach(function (apart, i) {
        if (apart) both[i].item = Object.assign({}, both[i].item, { apart: apart });
      });
      ['movie', 'show'].forEach(function (type) {
        totals[type] = Math.max(totals[type], lib.filter(function (x) { return typeOf(x.item) === type; }).length);
      });
      return { lib: lib, out: out, totals: totals, total: totals.movie + totals.show };
    }

    function suggestionCount() {
      var n = sheetOn ? 0 : options().length;
      return n ? n + (n === 1 ? ' suggestion' : ' suggestions') : '';
    }

    function askHint() { return unasked() && !exactTitle() ? 'Press Return to ask AI' : ''; }

    /* The field is the AI's and what it holds is not asked yet. */
    function unasked() { return pillAs === 'wish'; }

    function readOut(c, all, coming) {
      var parts = coming.length ? downloads.sections(coming).map(function (s) { return s.items.length + ' ' + lower(s.title); }) : [];
      if (c.lib.state === 'ok' && all.lib.length) parts.push((all.total > all.lib.length ? all.lib.length + ' of ' : '') + all.total + ' in your library');
      if (all.out.length) parts.push(all.out.length + ' ' + outTitle.toLowerCase());
      status.textContent = [parts.length
        ? parts.join(', ') + ' for “' + c.q + '”'
        : 'No matches in your library for “' + c.q + '”', suggestionCount(), askHint()].filter(Boolean).join('. ');
    }

    function headRow(key, title, count, of) {
      return {
        key: 'head-' + key,
        leads: true,
        make: function () {
          var head = groupHead(title, count, of);
          head.setAttribute('data-results-head', key);
          return head;
        },
        update: function (node) { setCount(node, count, of); }
      };
    }

    function skeletonRows(key) {
      return times(SKELETONS, function (n) { return { key: 'skel-' + key + n, make: skeleton, late: true }; });
    }

    function cardRows(list) {
      return list.map(function (x) {
        return { key: x.key, sig: JSON.stringify(x.item), make: function () { return x.build(x.item); } };
      });
    }

    function plain(key, node) { return { key: key, sig: key, make: function () { return node(); } }; }

    /* Put what is known about search *c* on the page. The library group goes
       up the moment it arrives; TMDB fills its own place when it does. */
    function paint(c) {
      if (current !== c) return;
      if (downloads) shownDownloads = downloadsOf(c.q);
      var lib = c.lib;
      var tmdb = c.tmdb;
      var cat = c.cat ? c.cat.state : 'ok';
      var all = gather(c);
      // The title a name and its year ask for stands first, of the library or not.
      var named = function (x) { return x && ai ? ai.ofYear(c.q, x.item) : 0; };
      [all.lib, all.out].forEach(function (list) { list.sort(function (a, b) { return named(b) - named(a); }); });
      var tmdbQuiet = tmdb.state === 'unconfigured' || (tmdb.state === 'ok' && !tmdb.items.length);
      var settled = lib.state !== 'loading' && tmdb.state !== 'loading' && cat !== 'loading';
      var coming = downloadsFor(c.q);
      var outsAll = all.out;
      all.out = all.out.filter(function (x) { return !coming.some(function (item) { return downloads.ref(item) === x.item.ref; }); });
      setPending(!settled);

      if (settled && !all.lib.length && !all.out.length && !coming.length) {
        var said = true;
        if (lib.state === 'failed' && (tmdbQuiet || tmdb.state === 'failed')) showFailed(SEARCH_FAILED);
        else if (lib.state === 'ok' && tmdbQuiet && cat === 'failed') showFailed(SEARCH_FAILED);
        else if (lib.state === 'ok' && tmdbQuiet && !pillsFor(c.q, c).length && !peopleFor(c.q, c).length) {
          if (cat === 'unknown') showFailed(CATEGORIES_FAILED);
          else {
            showNothing(c, tmdb.state === 'unconfigured');
            last = c;
          }
        } else said = false;
        if (said) {
          afterLib(c);
          autoAsk();
          return;
        }
      }
      // The first results of a page opened on a search wait for the library, which heads them, so
      // TMDB's heading is never drawn below a skeleton that then goes. A typed search shows its
      // skeleton at once; under reduced motion nothing may flash or snap, so it waits the same way.
      var libLate = lib.state === 'loading' && !lib.items;
      if (libLate && !c.opened && !c.lateTimer) {
        c.lateTimer = setTimeout(function () {
          c.late = true;
          // Once the library has answered, its answer is drawn already.
          if (c.lib.state === 'loading' && !c.lib.items) paint(c);
        }, LIB_WAIT_MS);
      }
      var firstDraw = (c.opened && !(live && live.kind === 'results')) || (core.reduceMotion() && !(live && live.drawn));
      if (firstDraw && !c.waited && libLate) {
        if (!c.waiting) c.waiting = setTimeout(function () { c.waited = true; paint(c); }, LIB_WAIT_MS);
        return;
      }
      clearTimeout(c.waiting);
      c.waited = true;
      holdResults();
      // Old results stay, dimmed, until the library answers.
      if (lib.state === 'loading' && live.drawn && !lib.items) {
        draw(c.q, c, live.model, false);
        return;
      }
      // And, a moment at most, until TMDB's answer is in too, so that the two are drawn in one step:
      // drawn alone, the library's would take away what TMDB found, to bring it back a moment later.
      if (live.drawn && tmdb.state === 'loading' && !tmdb.items && !c.refocus && !c.together) {
        if (!c.togetherTimer) {
          c.togetherTimer = setTimeout(function () {
            c.together = true;
            if (c.tmdb.state === 'loading') paint(c);
          }, TOGETHER_MS);
        }
        draw(c.q, c, live.model, false);
        return;
      }

      // People who are found alone are there until a title is.
      if (!settled && !all.lib.length && !all.out.length && live.who.classList.contains('is-alone') && peopleFor(c.q, c).length) {
        live.node.removeAttribute('aria-busy');
        draw(c.q, c, live.model, false);
        return;
      }

      var model = {
        q: c.q, loading: false, libs: all.lib, outs: all.out, outsAll: outsAll, noLead: false, noneFirst: false,
        totals: all.totals, libSkel: false, libFail: null, moreFail: null, outSkel: false, outFail: null,
        outHead: false, outBefore: c.before, extra: []
      };
      // A typed search shows only skeletons until the library answers: no heading over nothing, and
      // nothing below that would have to move up once the library has none. One the address
      // opened has waited for the library already, and goes on to draw what TMDB found.
      var libWaiting = lib.state === 'loading' && !lib.items;
      var libFirst = libWaiting && !c.opened && !(c.late && (all.out.length || tmdb.state === 'failed'));
      if (libFirst) {
        model.loading = true;
        model.libs = model.outs = model.outsAll = [];
      } else {
        // Past the wait, with something from TMDB to show, the library's own section is left out:
        // what TMDB found stands in place and the library's, if it has any, arrives above it.
        model.noLead = libWaiting;
        if (libWaiting && !c.opened) model.libs = [];
        else if (libWaiting) model.libSkel = true;
        else if (lib.state === 'failed') {
          model.libFail = { text: lib.text, again: function () { c.refocus = 'lib'; fetchLibrary(c); paint(c); } };
        } else if (c.moreFail) {
          model.moreFail = { text: c.moreFail.text, again: function () {
            var type = c.moreFail && c.moreFail.type;
            c.moreFail = null;
            loadMore(c, type);
            paint(c);
          } };
        }
        if (tmdb.state === 'loading' && !tmdb.items) {
          model.outSkel = true;
          // With nothing over them, skeletons stand alone: a heading waits for what it heads.
          model.outHead = !!(model.libs.length || model.libSkel || model.libFail || c.before.length);
        } else if (tmdb.state === 'failed') {
          model.outFail = { text: TMDB_FAILED, again: function () { c.refocus = 'tmdb'; fetchTmdb(c); paint(c); } };
          if (lib.state === 'ok' && !model.libs.length) {
            model.noneFirst = true;
            model.extra.push(plain('none', function () { return el('p', 'results-none', 'Nothing in your library matches'); }));
          }
        } else if (settled && !outsAll.length && !all.lib.length && lib.state === 'ok') {
          if (peopleFor(c.q, c).length) {
            model.extra.push({ key: NO_TITLE, sig: c.q, make: function () {
              var box = el('div', 'results-none');
              box.appendChild(el('p', '', 'No title matches “' + c.q + '”'));
              return meant(c, box);
            } });
          } else {
            model.extra.push(plain(NOTHING + c.q, function () { return meant(c, nothing(c.q, false)); }));
          }
        }
        // Said once there is a library result to put it under.
        if (tmdb.state === 'unconfigured' && (all.lib.length || (settled && lib.state === 'ok'))) {
          model.extra.push(plain('hint', function () { return hint(data); }));
        }
      }
      live.node.removeAttribute('aria-busy');
      live.drawn = lib.state !== 'loading';
      draw(c.q, c, model, settled);
      afterLib(c);
      refocus(c, 'lib', lib);
      refocus(c, 'tmdb', tmdb);
      if (settled) {
        last = c;
        askPreview();
        readOut(c, all, coming);
        autoAsk();
      }
    }

    /* What waits for the library's answer, once that is drawn. */
    function afterLib(c) {
      if (c.lib.state === 'loading' || !c.afterLib) return;
      c.afterLib();
      c.afterLib = null;
    }

    /* After a retry the line it was in is gone: put focus on the group's
       heading, or on the new Try again if it failed again. */
    function refocus(c, which, part) {
      if (c.refocus !== which || part.state === 'loading') return;
      var a = document.activeElement;
      c.refocus = null;
      if (a && a !== document.body && document.body.contains(a)) return;
      var target = live.node.querySelector('[data-results-fail="' + which + '"] .watch-results__retry') ||
        live.node.querySelector('[data-results-head="' + which + '"] .results-group__title');
      if (target) target.focus({ preventScroll: true });
    }

    /* Answers that land in the same frame, as the library's and TMDB's often do, are drawn in one step. */
    function paintSoon(c) {
      if (c.soon) return;
      c.soon = true;
      window.requestAnimationFrame(function () {
        c.soon = false;
        paint(c);
      });
    }

    /* Ask for one part of search *c*; what an earlier answer gave stays until this one is in. */
    function ask(c, part, url, read, failed) {
      c[part] = Object.assign({}, c[part], { state: 'loading' });
      (typeof url === 'function' ? url() : MM.api.get(url, { signal: c.ctrl.signal })).then(function (reply) {
        if (current !== c) return;
        c[part] = read(reply || {});
        paintSoon(c);
      }).catch(function (err) {
        if ((err && err.name === 'AbortError') || current !== c) return;
        c[part] = failed(err);
        paintSoon(c);
      });
    }

    /* *url*'s answers for what *c* searches for: of "similar to …", the title it names, and with *whole* all of
       its words too. */
    function searchAll(c, url, whole) {
      function get(w) { return MM.api.get(url + encodeURIComponent(w), { signal: c.ctrl.signal }); }
      return function () {
        if (!whole || c.find === c.q) return get(c.find);
        // The whole sentence rarely names a title: its search failing leaves what the title's found.
        return Promise.all([get(c.find), get(c.q).catch(function () { return null; })])
          .then(function (replies) { return joined(replies[0], replies[1]); });
      };
    }

    function joined(a, b) {
      a = a || {};
      b = b || {};
      var out = Object.assign({}, b, a);
      ['items', 'held', 'people'].forEach(function (k) {
        if (!a[k] && !b[k]) return;
        var seen = new Set();
        out[k] = (a[k] || []).concat(b[k] || []).filter(function (x) {
          var id = x.ref || x.href || x.key || x.person_id;
          if (seen.has(id)) return false;
          seen.add(id);
          return true;
        });
      });
      if (typeof a.total === 'number' || typeof b.total === 'number') out.total = Math.max(a.total || 0, b.total || 0, (out.items || []).length);
      return out;
    }

    function fetchLibrary(c) {
      ask(c, 'lib', searchAll(c, SEARCH_URL, true), function (reply) {
        var items = reply.items || [];
        return { state: 'ok', items: items, total: reply.total, totals: reply.totals, paged: items.length };
      }, function (err) {
        return { state: 'failed', text: MM.api.messageOf(err, SEARCH_FAILED) };
      });
    }

    function cardOf(key) {
      return core.toArray(live && live.kind === 'results' ? live.node.querySelectorAll('.watch-card') : []).filter(function (card) {
        return card.getAttribute('data-key') === key;
      })[0] || null;
    }

    function cardFrom(node, step) {
      for (var n = node[step]; n; n = n[step]) if (n.classList.contains('watch-card')) return n;
      return null;
    }

    function focusIsFree() {
      var active = document.activeElement;
      if (document.documentElement.classList.contains('has-ttl') || document.querySelector('.wl-dialog.active')) return false;
      return !active || active === document.body || !document.body.contains(active) || !!active.closest('.ui-toast.is-leaving');
    }

    /* An admin's change to a title Watch cannot open is read again where it was found. */
    document.addEventListener('mm:watch-admin', function (e) {
      var d = e.detail;
      var key = d.showRk ? 'show:' + d.showRk : 'id:' + d.id;
      var card = current && cardOf(key);
      if (!card) return;
      card.classList.toggle('is-working', d.phase === 'busy');
      core.toArray(card.querySelectorAll('[data-watch-more]')).forEach(function (more) {
        if (d.phase === 'busy') more.setAttribute('aria-disabled', 'true');
        else more.removeAttribute('aria-disabled');
      });
      if (d.phase !== 'done') return;
      var next = cardFrom(card, 'nextElementSibling') || cardFrom(card, 'previousElementSibling');
      current.afterLib = function () {
        var to = cardOf(key) || next;
        // The menu or the dialog gave the focus back to a button that is gone, or to an Undo that is going.
        if (!focusIsFree()) return;
        var control = to && live && live.node.contains(to) && core.controlIn(to, '[data-watch-more]');
        if (control) control.focus({ preventScroll: true });
        else input.focus({ preventScroll: true });
      };
      fetchLibrary(current);
    });

    function fetchTmdb(c) {
      // Of "similar to …", TMDB's few searches are not spent on the sentence.
      ask(c, 'tmdb', searchAll(c, TMDB_URL, false), function (reply) {
        if (reply.tmdb_configured === false) return { state: 'unconfigured' };
        var found = reply.people || [];
        found.forEach(function (p) { people.set(p.person_id, p); });
        return { state: 'ok', items: reply.items || [], held: reply.held || [], people: found };
      }, function () { return { state: 'failed' }; });
    }

    /* "popular action movies" is also the category's own list. Until the
       categories are in, it may name one. */
    function askCategory(c, before) {
      if (!explore.known()) {
        c.cat = { state: 'loading' };
        explore.categories().then(function () {
          if (current !== c) return;
          c.cat = null;
          if (explore.known()) askCategory(c, before);
          else if (c.q.length > 1) c.cat = { state: 'unknown' };
          paint(c);
        });
        return;
      }
      var asked = explore.parse(c.q);
      if (!asked.exact) return;
      c.cat = before && { items: before.items };
      fetchCategory(c, asked);
    }

    function fetchCategory(c, asked) {
      ask(c, 'cat', explore.url(asked.exact, asked, 1), function (reply) {
        return { state: 'ok', items: reply.items || [] };
      }, function () { return { state: 'failed' }; });
    }

    /* ── Searching ── */

    function setEmptied(on) {
      clearTimeout(emptiedTimer);
      emptied = on;
      if (on) emptiedTimer = setTimeout(function () { emptied = false; }, STEP_MS);
    }

    /* Keep ?q= in the address: a search is an entry, so Back returns to what it was
       typed over, and what is typed next stays in it. *inPlace*: nobody typed it. */
    function syncUrl(q, inPlace) {
      if (q && !inPlace && address.value('search') === null) {
        address.push('search', address.url(Object.assign({}, PAGE_PARAMS, { q: q })));
        // Outlives a reload: emptied, the search gives way to that.
        window.history.replaceState(Object.assign({}, window.history.state, { mmOver: true }), '');
        return;
      }
      var to = address.url({ q: q || null });
      var at = address.location();
      if (to !== at.pathname + at.search + at.hash) address.replace('search', to);
    }

    function showResults(q, inPlace) {
      // Where the rows stood is kept with the entry they are left in.
      var rows = view === 'browse' && !browse.hidden;
      if (rows) syncUrl(q, inPlace);
      show('results');
      if (!rows) syncUrl(q, inPlace);
    }

    function run(inPlace) {
      var q = input.value.trim();
      stop();
      if (!q) {
        syncUrl(q);
        status.textContent = '';
        show('browse');
        return;
      }
      showResults(q, inPlace);
      offerAsk(q);
      if (asking && asking.item && asking.item.like) ai.lookSimilar(asking.item);
      var known = last && last.q === q ? last : null;
      var c = {
        q: q, ctrl: new AbortController(), refocus: null, opened: !!inPlace,
        // Of "similar to …", the title it names is searched for too, with or without the AI.
        find: (ai && ai.similarOf(q)) || q,
        lib: known && { items: known.lib.items, total: known.lib.total, totals: known.lib.totals }, tmdb: known && { items: known.tmdb.items, held: known.tmdb.held }, cat: null,
        // What is on the page already and fits may stay while TMDB is asked.
        before: last && !known ? gather(last).out.filter(function (x) { return begins(x.item.title, q.toLowerCase()); }) : [],
        busy: false, moreFail: null, done: new Set(), dropped: new Set(), noPreview: new Set()
      };
      current = c;
      setPending(true);
      // Emptied now, so the same answer is read out again when it comes.
      status.textContent = '';
      fetchLibrary(c);
      if (data.tmdb_configured !== true) c.tmdb = { state: 'unconfigured' };
      else fetchTmdb(c);
      if (canExplore()) askCategory(c, known && known.cat);
      paint(c);
      if (live && live.kind === 'results' && live.drawn && !c.lib.items) live.node.setAttribute('aria-busy', 'true');
    }

    /* Every key: the bar and the suggestions answer at once, the server is asked
       when the person pauses, for longer inside a word that an input method is
       still composing. */
    function typed(now, inWord) {
      var q = ownWords = input.value.trim();
      clearTimeout(timer);
      pauseOn(q, now);
      composed = inWord ? input.value : '';
      if (tokened) setToken(null);
      sync();
      stop();
      if (!q && address.value('search') !== null && (window.history.state || {}).mmOver) {
        openSheet(false);
        if (emptied) return;
        setEmptied(true);
        address.back('search', function () {
          setEmptied(false);
          // What opens there takes the focus.
          input.focus({ preventScroll: true });
          openSheet(address.top() === null);
        });
        return;
      }
      if (!q || now) {
        openSheet(false);
        run();
        if (!input.value) openSheet(focused());
        return;
      }
      openSheet(false);
      if (address.value('search') === null) showResults(q);
      else show('results');
      offerAsk(q);
      holdResults();
      draw(q, null, live.model, false);
      if (canExplore() && !explore.known()) {
        explore.categories().then(function () {
          if (!current && live && live.kind === 'results' && input.value.trim() === q) draw(q, null, live.model, false);
        });
      }
      setPending(true);
      timer = setTimeout(run, inWord ? COMPOSING_MS : SEARCH_DELAY_MS);
    }

    function fill(text) {
      input.value = text;
      input.focus({ preventScroll: true });
      typed(true);
      record(text);
    }

    /* Empty the bar: the text, or the category or person in it. */
    function clearSearch() {
      if (tokened) {
        setToken(null);
        address.push(null, address.url(PAGE_PARAMS));
      }
      input.value = '';
      input.focus({ preventScroll: true });
      typed(true);
      sync();
    }

    input.addEventListener('input', function (e) { typed(false, e.isComposing === true); });
    // Not for a word that was searched for, nor one that a page has taken out of the field.
    input.addEventListener('compositionend', function () {
      if (composed && composed === input.value && !(current && current.q === composed.trim())) typed(false);
    });
    input.addEventListener('keydown', function (e) {
      if (composing(e)) return;
      // Any key but these opens the shut field again, ahead of what the key does in it.
      if (shutByKey && !/^(Escape|Tab|Shift|Control|Alt|Meta)$/.test(e.key)) reopen();
      if (/^Arrow/.test(e.key) && !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
        if (e.key === 'ArrowDown' && !sheetOn && !stops().length) {
          openSheet(true);
          if (sheetOn) e.preventDefault();
        } else if (step(e.key)) {
          e.preventDefault();
        }
        return;
      }
      if (e.key === 'Escape') {
        var going = askShown() && asking.item.state === 'thinking' ? asking.item : null;
        if (picked) pick(null);
        else if (going) {
          ai.stop(going);
          ai.keep({ q: null });
        } else if (input.value) clearSearch();
        else if (sheetOn || (phone.matches && box.classList.contains('is-focus'))) shutField();
        else return; // the page's: on a category's page it goes back
        e.preventDefault();
        return;
      }
      if (e.key === 'Tab') {
        // At once: the browser looks for the next stop as soon as this is over.
        openSheet(false);
        return;
      }
      if (e.key === 'Backspace' && !input.value && tokened) {
        e.preventDefault();
        clearSearch();
        return;
      }
      // An Enter held down asks for nothing new.
      if (e.key !== 'Enter' || e.repeat) return;
      e.preventDefault();
      if (picked) {
        picked.click();
        return;
      }
      if (tokened || !input.value) return;
      // A wish is asked over a title of its words; a title is opened.
      var exact = exactTitle();
      var q = input.value.trim();
      var wish = !!ai && ai.fits(q, isTitle(q)) && /^(new|refused)$/.test(ai.question('ask', q).state);
      if (exact && !wish) {
        exact.click();
        return;
      }
      askTyped();
    });

    // Only someone's own press or Tab opens the sheet: scripts put focus here too.
    var tabbed = false;
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab') return;
      tabbed = true;
      setTimeout(function () { tabbed = false; });
    }, true);
    input.addEventListener('focus', function () {
      sync();
      if (tabbed) openSheet(true);
    });
    // A menu opened from a preview over the sheet takes the focus: the sheet stays under it.
    function overSheet() { return [document.querySelector('.pv-layer'), byId('watch-keep-menu')]; }
    function inOver(n) { return !!n && overSheet().some(function (o) { return !!o && o.contains(n); }); }
    function holdsSheet(n) { return !!n && (n === input || sheet.contains(n) || inOver(n)); }
    // A finger's press outside the sheet and what stands over it drops the focus too, and that one closes it.
    var pressedOut = false;
    document.addEventListener('pointerdown', function (e) { pressedOut = !holdsSheet(e.target) && !box.contains(e.target); }, true);
    document.addEventListener('keydown', function () { pressedOut = false; }, true);
    /* *fromOver*: the focus left a preview or its menu, or the field gave it to one. Dropped there with
       nowhere to go, as when a Keep takes the card away, it comes back to the field, or with a finger
       to the sheet itself, where it raises no keyboard. */
    function letGo(fromOver) {
      setTimeout(function () {
        var at = document.activeElement;
        if (holdsSheet(at)) return;
        var finger = core.coarsePointer();
        if (fromOver && (!at || at === document.body) && !(finger && pressedOut)) {
          (finger ? sheet : input).focus({ preventScroll: true });
          return;
        }
        openSheet(false);
        pick(null);
        if (!input.value) restHint();
      });
    }
    // Safari gives a pressed menu item no focus: the field may have it back before the Keep button does.
    input.addEventListener('blur', function (e) {
      shutByKey = false;
      sync();
      letGo(inOver(e && e.relatedTarget));
    });
    document.addEventListener('focusout', function (e) {
      if (sheetOn && e.target !== input && !sheet.contains(e.target) && holdsSheet(e.target)) letGo(true);
    });
    box.addEventListener('mousedown', function (e) {
      if (clear.contains(e.target)) { e.preventDefault(); return; } // the caret stays
      if (shutByKey) reopen();
      if (e.target !== input) e.preventDefault();
      // Now, not after the press as the browser would: the field opens before the sheet sets its words.
      if (!focused()) input.focus({ preventScroll: true });
      openSheet(true);
    });
    // The caret stays in the bar while an option is pressed.
    sheet.addEventListener('mousedown', function (e) { e.preventDefault(); });
    results.addEventListener('mousedown', function (e) {
      if (e.target.closest('.watch-suggestion')) e.preventDefault();
    });
    results.addEventListener('click', function (e) {
      var q = input.value.trim();
      if (view === 'results' && q === ownWords && e.target.closest('.watch-suggestion, [data-title-ref], a.results-top__go')) record(pickedAs(q, e.target));
    });
    veil.addEventListener('click', leaveSheet);
    clear.addEventListener('click', function () {
      if (sheetOn) leaveSheet();
      else clearSearch();
    });

    function modalOpen() {
      return core.toArray(document.querySelectorAll('[aria-modal="true"]')).some(function (n) { return n.getClientRects().length > 0; });
    }

    document.addEventListener('keydown', function (e) {
      if (e.key !== '/' || e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
      var a = document.activeElement;
      if (a && (/^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName) || a.isContentEditable || (a.closest && a.closest('[role="menu"]')))) return;
      // Inert: under the storage panel, which is no aria-modal.
      if (modalOpen() || input.closest('[inert]')) return;
      e.preventDefault();
      // On a screen of little height the bar goes with the page.
      if (box.getBoundingClientRect().top < 0) toTop();
      input.focus({ preventScroll: true });
      input.select();
      openSheet(true);
    });

    window.addEventListener('pageshow', function (e) { if (e.persisted) openSheet(false); });

    if (window.visualViewport) {
      ['resize', 'scroll'].forEach(function (type) { window.visualViewport.addEventListener(type, fitSheet); });
    }
    fitSheet();
    window.addEventListener('resize', function () {
      if (!focused()) hintText.textContent = rest();
      fitAgain();
      // What a row holds more than fits changes with its width.
      if (live && live.kind === 'results') Object.keys(live.groups).forEach(measure);
    });
    window.addEventListener('scroll', maybeMore, { passive: true });
    window.MMWatch.search.drop = drop;
    // The meter's words arrive after the page, and change; so do the bar's insets.
    if (window.ResizeObserver) {
      // In the next frame: it may change the meter's size itself.
      var sized = new window.ResizeObserver(function () { window.requestAnimationFrame(fitBetween); });
      // The meter too: it can lose its room inside an island that stays as wide.
      [end, bar.querySelector('.brand'), bar, meter].forEach(function (n) { if (n) sized.observe(n); });
    }
    // The Downloads control's word comes and goes: what was dropped to make room for it comes back.
    var chip = bar.querySelector('.dl-chip');
    if (chip && window.MutationObserver) new window.MutationObserver(fitAgain).observe(chip, { attributes: true, attributeFilter: ['class'] });
    bar.addEventListener('focusin', sync);
    bar.addEventListener('focusout', function () { setTimeout(sync); });
    // WebKit still has the old width as it tells of a resize.
    phone.addEventListener('change', function () { window.requestAnimationFrame(fitAgain); });
    // Words that grow in a meter as wide as it can be do not change its size.
    if (meter && window.MutationObserver) {
      new window.MutationObserver(fitAgain).observe(meter, { childList: true, characterData: true, subtree: true });
    }

    /* ── A page in the results' place ── */

    window.MMWatch.search.stage = {
      /* *node* takes the place of what stands under the bar; *what* names it there. *atOnce*: as show's. */
      open: function (node, name, what, atOnce) {
        stop();
        input.value = '';
        openSheet(false);
        pick(null);
        show('page', atOnce);
        hideAsk();
        hold('page', name, node);
        status.textContent = '';
        setToken(what);
        input.blur();
        toTop();
      },
      token: setToken,
      close: function (until) {
        if (tokened) setToken(null);
        if (view === 'page') show('browse', false, until);
      },
      say: function (text) { status.textContent = text; },
      rise: rise,
      grow: grow,
      spring: spring,
      face: face,
      head: groupHead,
      data: data
    };

    function downloadsOf(q) { return JSON.stringify(downloadsFor(q)); }

    // They come in, or are there, while the search is on show.
    if (downloads) {
      window.MM.downloading.subscribe(function () {
        countComing();
        var c = current;
        if (!c || view !== 'results') return;
        followDownload();
        if (shownDownloads !== downloadsOf(c.q)) paint(c);
      });
    }

    address.layer({
      name: 'search',
      depth: 30,
      params: ['q'],
      heading: function (q) { return 'Search: ' + q; },
      read: function (here) {
        return (here.params.get('q') || '').trim() || null;
      },
      open: function (q, how) {
        if (how === 'pop') setEmptied(false);
        if (input.value.trim() === q && (how === 'start' || (current && current.q === q))) return;
        input.value = q;
        if (tokened) setToken(null);
        sync();
        run();
        askAgain();
      },
      close: function (how) {
        var again = emptied && input.value.trim();
        var text = input.value;
        setEmptied(false);
        // Whatever else was opened says what stands here now.
        if (how === 'push') return;
        // Typed since, it is a search of its own in the entry the step led to.
        if (again) {
          setTimeout(function () {
            // A page the step led to took the field.
            if (view === 'page' && !input.value) {
              input.value = text;
              typed(true);
            } else if (current && current.q === input.value.trim()) {
              syncUrl(current.q);
            }
          });
          return;
        }
        stop();
        input.value = '';
        sync();
        status.textContent = '';
        if (view === 'results') show('browse');
      }
    });

    address.layer({
      name: 'like',
      depth: 25,
      params: ['like'],
      heading: function (ref) {
        var was = ai && ai.keptLike(ref);
        return was ? 'Like ' + was.name : null;
      },
      read: function (here) {
        var ref = here.params.get('like');
        var other = ['q', 'genre', 'person', 'all'].some(function (key) { return here.params.get(key); });
        return ai && !other && LIKE_RE.test(ref || '') ? ref : null;
      },
      open: function (ref) {
        // Only what the person asked for here is asked for again.
        (ai.state() ? Promise.resolve() : ai.load()).then(function () {
          if (address.value('like') !== ref) return;
          var was = ai.keptLike(ref);
          if (was) showLike(ref, was.name, was.poster, was.asked);
          else address.replace('like', address.url({ like: null }));
        });
      },
      close: function () { if (view === 'page' && live && live.node.classList.contains('results-page--like')) window.MMWatch.search.stage.close(); }
    });

    window.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || e.defaultPrevented || composing(e) || address.top() !== 'like') return;
      e.preventDefault();
      address.back('like');
    });

    sync();
    // Placed before it is first drawn, and only then free to move.
    fitBetween();
    window.requestAnimationFrame(function () { window.requestAnimationFrame(function () { bar.classList.add('is-placed'); }); });
    hintText.textContent = rest();
    sayList();
    showExamples();
    if (canExplore()) explore.categories();
    // Without TMDB too: there is no AI then, and an admin is told why.
    if (ai) ai.load().then(askAgain);
    window.MMWatch.search.like = like;
    window.MMWatch.search.canLike = canLike;
    // A value the browser put back (going back to the page) gets its results.
    if (input.value.trim()) run(true);
    // Nothing the address names after all: the rows.
    setTimeout(function () { if (view === 'results' && !live && !current) show('browse'); });
  }

  window.MMWatch.search = { init: initSearch, card: libraryCard, tmdbCard: buildTmdbCard, glide: glide, isHeld: isHeld, composing: composing };
})();
