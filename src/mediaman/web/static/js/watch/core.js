/* Watch: helpers the other modules under watch/ share, on window.MMWatch.core.
 * Load this first.
 */
(function () {
  'use strict';

  function byId(id) { return document.getElementById(id); }

  var el = window.MM.dom.el;

  function toArray(list) { return Array.prototype.slice.call(list); }

  /* "1 season", "3 seasons": *many* is the word for more than one, where it is not *one* and an s. */
  function plural(n, one, many) { n = Number(n || 0); return n.toLocaleString('en-GB') + ' ' + (n === 1 ? one : many || one + 's'); }

  /* A poster's title, a box for each word, as _watch_card.html draws it: a line breaks only
     between words, and a word wider than the poster ends in an ellipsis. */
  function posterTitle(text) {
    var title = el('span', 'watch-card__title');
    String(text || '').trim().split(/\s+/).forEach(function (word, i) {
      if (!word) return;
      if (i) title.appendChild(document.createTextNode(' '));
      title.appendChild(el('span', 'watch-card__word', word));
    });
    return title;
  }

  /* The download state on a poster, or null when the title can be downloaded. *inLibrary* counts
     as Ready where nothing is downloading or wrong with it. */
  function stateBadge(state, pct, inLibrary) {
    var look;
    var kind;
    var text;
    var said = '';
    // All of it is in and still in the queue: the import is all that is left.
    if (window.MM.downloading.importing(state, pct)) {
      look = 'i-arrow-down';
      kind = 'downloading';
      text = 'Importing';
    } else if (state === 'downloading') {
      look = 'i-arrow-down';
      kind = 'downloading';
      if (typeof pct === 'number') {
        said = 'Downloading ';
        text = pct + '%';
      } else {
        text = 'Downloading';
      }
    } else if (state === 'queued') {
      look = 'i-clock';
      kind = 'queued';
      text = window.MM.downloading.label.queued;
    } else if (state === 'needs_attention') {
      look = 'i-triangle-exclamation';
      kind = 'queued';
      text = window.MM.downloading.label.needs_attention;
    } else if (inLibrary || state === 'in_library' || state === 'partial') {
      look = 'i-check';
      kind = 'in';
      text = 'Ready';
    } else {
      return null;
    }
    var badge = el('span', 'watch-badge watch-badge--state watch-badge--' + kind);
    badge.appendChild(window.MM.dom.icon(look));
    if (said) badge.appendChild(el('span', 'sr-only', said));
    badge.appendChild(document.createTextNode(text));
    return badge;
  }

  var copies = 0;

  /* A deep copy whose masks are its own: a reference to an id met twice finds the first, and
     where that one is hidden, Chromium draws without the mask. Each page the server sends
     numbers its masks from 1, so a node from a page fetched later is copied here too. */
  function copy(node) {
    var twin = document.importNode(node, true);
    var n = ++copies;
    toArray(twin.querySelectorAll('mask[id]')).forEach(function (mask) {
      var was = 'url(#' + mask.getAttribute('id') + ')';
      var id = mask.getAttribute('id') + '-' + n;
      mask.setAttribute('id', id);
      toArray(twin.querySelectorAll('[mask]')).forEach(function (g) {
        if (g.getAttribute('mask') === was) g.setAttribute('mask', 'url(#' + id + ')');
      });
    });
    return twin;
  }

  /* Only same-site paths may become a link or image address. Browsers drop
     tabs and newlines from a URL, so "/\t/host" would become "//host". */
  function safePath(value) {
    return typeof value === 'string' && value.charAt(0) === '/' &&
      value.charAt(1) !== '/' && value.charAt(1) !== '\\' && !/[\t\n\r]/.test(value) ? value : '';
  }

  /* A library poster at *width*, not the full 600; TMDB's, and one already sized, are left alone. */
  function posterAt(url, width) {
    return url.indexOf('/api/poster/') === 0 && url.indexOf('?') < 0 ? url + '?w=' + width : url;
  }

  /* Give *img* the poster *url* at the width a card draws it, up to about 180 CSS pixels: 200 on a
     1x screen, 480 on a 2x or 3x one. TMDB's, and one already sized, come as they are. */
  function cardPoster(img, url) {
    var at = posterAt(url, 200);
    img.setAttribute('src', at);
    if (at !== url) img.setAttribute('srcset', at + ' 1x, ' + posterAt(url, 480) + ' 2x');
  }

  function toast(message, opts) {
    if (window.UIFeedback) window.UIFeedback.toast(message, opts);
  }

  /* What a request is told about email: the line, and where to change it. *mail* is the
     server's word, "on", "off" (ready emails turned off), "none" (no address) or null (the
     server sends no mail, so nothing is said of email). */
  var SETTINGS_URL = '/?you=profile/notifications';

  function mailLine(mail) {
    if (mail === 'on') return 'You’ll get an email when it’s ready.';
    if (mail === 'none') return 'No email is set up, so you won’t be told by email.';
    if (mail === 'off') return 'Ready emails are turned off, so you won’t be told by email.';
    return '';
  }

  /* The toast's options: where to change it when no email will come. */
  function queuedAgainOpts(mail) {
    var opts = { variant: 'success' };
    if (mail === 'none' || mail === 'off') {
      opts.action = { label: 'Notification settings', onClick: function () { window.location.href = SETTINGS_URL; } };
    }
    return opts;
  }

  function toastQueuedAgain(name, mail) {
    var line = mailLine(mail);
    toast(name + ' is queued to download again.' + (line ? ' ' + line : ''), queuedAgainOpts(mail));
  }

  /* A line from the card's button knows nothing of the person's email: ask, and promise
     nothing if the answer does not come. */
  function toastQueuedAgainAsking(name) {
    window.MM.api.get('/api/users/me/notifications').then(function (n) {
      toastQueuedAgain(name, !n.mail_ready ? null : !n.email ? 'none' : n.ready ? 'on' : 'off');
    }, function () { toastQueuedAgain(name, null); });
  }

  /* The sparkle with its stars as paths of its own, so they can twinkle: WebKit runs no
     animation inside what a <use> copies. */
  function sparkle() {
    var icon = window.MM.dom.icon('i-sparkles');
    var symbol = byId('i-sparkles');
    var use = icon.querySelector('use');
    if (!symbol || !use) return icon;
    icon.setAttribute('viewBox', symbol.getAttribute('viewBox'));
    icon.setAttribute('overflow', 'visible');
    toArray(symbol.childNodes).forEach(function (n) { icon.insertBefore(n.cloneNode(true), use); });
    use.remove();
    return icon;
  }

  /* The mark of something an AI chose: the icon and the words. */
  function aiLabel(text) {
    var label = el('span', 'ai-label');
    label.appendChild(sparkle());
    label.appendChild(document.createTextNode(text));
    return label;
  }

  /* ── Motion ── */

  /* What a viewer is told when the server could not add a title: never which service it was, and a
     try again only where one could work. Null for an admin, who is told the reason, and for any answer
     that is not the server's failing. */
  function isAdmin() {
    var node = document.getElementById('watch-page-data');
    try { return !!(node && JSON.parse(node.textContent).is_admin); } catch (e) { return false; }
  }

  function viewerRefusal(err) {
    if (isAdmin() || !err || !(err.status >= 500)) return null;
    return err.data && err.data.retry === false ? 'It can’t be added right now.' : 'Try again later.';
  }

  function reduceMotion() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  function coarsePointer() {
    return window.matchMedia('(pointer: coarse)').matches;
  }

  function token(name, fallback) {
    var value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function tokenMs(name, fallback) {
    var value = token(name, '');
    if (!value) return fallback;
    return /ms$/.test(value) ? parseFloat(value) : parseFloat(value) * 1000;
  }

  /* Ease a node that was just put on the page in (the shared .fade-in). */
  function fadeIn(node) {
    node.classList.remove('fade-in');
    void node.offsetWidth; // restart the animation when the node is reused
    node.classList.add('fade-in');
  }

  /* How long a kept card takes to leave its row: all of it within
     --dur-slow. It fades and shrinks for --dur, and its slot starts closing
     at 0.6 of the whole, so the cards after it have settled by the end. */
  function cardExit() {
    var total = tokenMs('--dur-slow', 250);
    var fade = Math.min(tokenMs('--dur', 200), total);
    return { fade: fade, closeAt: Math.round(total * 0.6), total: total };
  }

  /* The part of the window the bar does not cover. */
  function clearArea() {
    var area = { top: 0, bottom: window.innerHeight };
    toArray(document.querySelectorAll('.nav-glass')).forEach(function (bar) {
      if (getComputedStyle(bar).display === 'none') return;
      area.top = Math.max(area.top, bar.getBoundingClientRect().bottom);
    });
    return area;
  }

  /* A card far out of sight hides its buttons, which then take no focus: one about to be given it
     is drawn, and watch/card-tools.js hides it again once the focus has left. */
  function drawTools(node) {
    var far = node.closest && node.closest('.watch-card.is-far');
    if (far) far.classList.remove('is-far');
  }

  /* Focus a node without the instant jump focus() makes to show it; once
     whatever is collapsing has settled, scroll to it only if it is out of
     sight. */
  function focusSoftly(node) {
    drawTools(node);
    node.focus({ preventScroll: true });
    var reduce = reduceMotion();
    setTimeout(function () {
      if (document.activeElement !== node) return;
      var edge = 8;
      var area = clearArea();
      var r = node.getBoundingClientRect();
      var by = 0;
      if (r.top < area.top) by = r.top - area.top - edge;
      else if (r.bottom > area.bottom) by = Math.min(r.bottom - area.bottom + edge, r.top - area.top - edge);
      if (by) window.scrollBy({ top: by, behavior: reduce ? 'auto' : 'smooth' });
    }, reduce ? 0 : Math.max(cardExit().total, tokenMs('--dur-slow', 250)));
  }

  /* Where the focus goes when nothing nearer is left: the search, whose keyboard would come up
     on a touch screen, so there the page. */
  function spareFocus() { return byId(coarsePointer() ? 'main-content' : 'watch-search'); }

  /* A node put in another place starts its CSS animations again, so a view
     that has eased in must not carry .fade-in when a swap moves it: it would
     blink back to nothing. */
  function settle(node) {
    node.classList.remove('fade-in');
    toArray(node.querySelectorAll('.fade-in')).forEach(function (n) { n.classList.remove('fade-in'); });
  }

  /* The cross-fades still running, by the stack that holds them: the node
     fading in, the fade-outs, and who waits for the end. */
  var _fades = new WeakMap();

  /* End the cross-fade *stack* holds at once: every other node goes and
     *keep* (by default the node fading in, unless it was dropped) stands
     alone where the stack was. */
  function endFade(stack, keep) {
    var fade = _fades.get(stack);
    if (!fade) return;
    _fades.delete(stack);
    if (keep === undefined) keep = fade.live.parentNode === stack ? fade.live : null;
    toArray(stack.children).forEach(function (n) {
      if (n === keep) return;
      n.remove();
      n.removeAttribute('inert');
    });
    fade.anims.forEach(function (a) { a.cancel(); });
    if (keep) {
      keep.style.gridArea = stack.style.gridArea;
      settle(keep);
    }
    if (stack.parentNode) {
      // Moving a node takes the focus off what is in it.
      var active = document.activeElement;
      if (keep) stack.replaceWith(keep);
      else stack.remove();
      if (keep && keep.contains(active)) active.focus({ preventScroll: true });
    }
    fade.waiting.forEach(function (resolve) { resolve(); });
  }

  /* Swap *oldNode* for *newNode* in place: both sit in one grid cell while
     the old fades out and the new fades in, so nothing around them moves.
     The node fading out is inert, so nothing that looks for the view finds
     it. A swap of any node of a cross-fade still running joins it: all but
     the newest node fade out from where they are, and the end leaves the
     newest alone (or nothing, if it was dropped meanwhile). Returns a promise
     that settles once the old node is gone. */
  function swap(oldNode, newNode) {
    var stack = oldNode.parentNode;
    if (!stack) return Promise.resolve();
    var fade = _fades.get(stack);
    newNode.removeAttribute('inert');
    if (reduceMotion() || !oldNode.animate) {
      if (fade) endFade(stack, newNode);
      else oldNode.replaceWith(newNode);
      return Promise.resolve();
    }
    if (!fade) {
      settle(oldNode);
      stack = el('div');
      stack.style.display = 'grid';
      stack.style.gridArea = oldNode.style.gridArea;
      oldNode.replaceWith(stack);
      stack.appendChild(oldNode);
      oldNode.style.gridArea = '1 / 1';
      fade = { gen: 0, live: null, anims: [], waiting: [] };
      _fades.set(stack, fade);
    }
    stack.appendChild(newNode);
    newNode.style.gridArea = '1 / 1';
    var gen = ++fade.gen;
    fade.live = newNode;
    var opts = { duration: tokenMs('--dur', 200), easing: token('--ease-out', 'ease-out') };
    toArray(stack.children).forEach(function (n) {
      if (n === newNode) return;
      n.setAttribute('inert', '');
      var from = parseFloat(getComputedStyle(n).opacity);
      var out = n.animate([{ opacity: isNaN(from) ? 1 : from }, { opacity: 0 }], Object.assign({ fill: 'forwards' }, opts));
      fade.anims.push(out);
      out.onfinish = function () { if (fade.gen === gen) endFade(stack); };
    });
    newNode.animate([{ opacity: 0 }, { opacity: 1 }], opts);
    return new Promise(function (resolve) { fade.waiting.push(resolve); });
  }

  var flights = new WeakMap(); // the slide each node is on

  /* Take the places of *nodes* now; the function returned, called after the
     page has been rearranged, slides each from where it was to where it is. */
  function flip(nodes) {
    var first = toArray(nodes).map(function (node) {
      return { node: node, rect: node.getBoundingClientRect() };
    });
    return function play() {
      if (reduceMotion()) return;
      var opts = { duration: tokenMs('--dur', 200), easing: token('--ease-out', 'ease-out') };
      // One still on its way slides on from where it is seen.
      first.forEach(function (f) { if (flights.has(f.node)) flights.get(f.node).cancel(); });
      // Every place is read before any slide starts, so the page is laid out once, not once a node.
      var nows = first.map(function (f) { return f.node.animate ? f.node.getBoundingClientRect() : null; });
      var moved = []; // { node, dx, dy } of the slides started so far, in order
      first.forEach(function (f, i) {
        if (!nows[i]) return;
        // A node inside one already sliding (or the same node again) starts out carried by it.
        var dx = f.rect.left - nows[i].left;
        var dy = f.rect.top - nows[i].top;
        moved.forEach(function (m) {
          if (m.node.contains(f.node)) { dx -= m.dx; dy -= m.dy; }
        });
        if (!dx && !dy) return;
        moved.push({ node: f.node, dx: dx, dy: dy });
        var flight = f.node.animate([
          { transform: 'translate(' + dx + 'px, ' + dy + 'px)' },
          { transform: 'none' }
        ], opts);
        if (flight) flights.set(f.node, flight);
      });
    };
  }

  /* ── Watched marks ──
     The markup of _watch_card.html's mark macros; watch/marks.js works them.
     A mark is "<kind>/<key>": movie, episode, season or show, and its key; or, of a title
     the library does not hold, its tmdb_ref. */

  var MARK_RE = /^(movie|episode|season|show)\/[0-9]{1,18}$/;
  var TMDB_RE = /^tmdb-(movie|tv)-[0-9]{1,18}$/;

  function tmdbRef(item) { return item && TMDB_RE.test(item.tmdb_ref || '') ? item.tmdb_ref : ''; }

  function markOf(item) {
    var mark = item && item.mark_kind + '/' + item.mark_key;
    return mark && MARK_RE.test(mark) ? mark : tmdbRef(item);
  }

  /* "Mark show as watched": what a card's eye does. */
  function markLabel(mark) {
    var kind = { episode: 'episode ', season: 'season ', show: 'show ', 'tmdb-tv': 'show ' }[mark.split(/\/|-\d/)[0]] || '';
    return 'Mark ' + kind + 'as watched';
  }

  /* Put *text* in a card's caption, as _watch_card.html's caption macro does. */
  function caption(node, text) {
    function add(to, name, s) { return to.appendChild(el('span', 'watch-card__' + name, s)); }
    function words(to, s) { to.appendChild(document.createTextNode(s)); }
    /* "1 h 5 min left", drawn "1h 5m left" on a phone. */
    function time(to, s) {
      s.split(/( h| min)(?= |$)/).forEach(function (part) {
        var unit = { ' h': 'h', ' min': 'm' }[part];
        if (!unit) { if (part) words(to, part); return; }
        add(to, 'wide', part);
        var short = add(to, 'unit');
        short.setAttribute('data-unit', unit);
        short.setAttribute('aria-hidden', 'true');
      });
    }
    var parts = text.split(' · ');
    var kind = /^(Movie|TV|Anime)$/.test(parts[0]) && parts.length > 1;
    var episode = /^S\d+$/.test(parts[0]) && /^E\d+$/.test(parts[1]);
    node.textContent = '';
    if (!kind && !episode && !(/^E\d+$/.test(parts[0]) && parts.length > 1)) {
      if (text) words(node, text);
      return node;
    }
    var lead = add(node, 'lead', parts[0]);
    var rest = parts.slice(1);
    if (episode) {
      add(lead, 'said', ' ·');
      words(lead, ' ' + rest.shift());
    }
    if (!rest.length) return node;
    add(lead, 'said', ' · ');
    var tail = add(node, 'tail');
    if (rest.length > 1) add(tail, 'mid', rest.slice(0, -1).join(' · ') + ' · ');
    var last = rest[rest.length - 1];
    var left = !kind && / left$/.test(last);
    time(rest.length > 1 ? add(tail, 'end') : tail, left ? last.slice(0, -5) : last);
    if (left) add(node, 'left', ' left');
    return node;
  }

  /* The mark on a poster. */
  function watchedBadge() {
    var badge = el('span', 'watch-badge watch-badge--watched');
    badge.appendChild(window.MM.dom.icon('i-eye'));
    badge.appendChild(el('span', 'watch-badge__word', 'Watched'));
    return badge;
  }

  /* What critics scored a title, the markup of _watch_card.html's scores(): Rotten Tomatoes, fresh
     from 60%, and IMDb, else TMDB. Null where it has neither. */
  function scores(item) {
    var rt = typeof item.rt === 'number' && item.rt >= 0 && item.rt <= 100 ? Math.round(item.rt) : null;
    var imdb = typeof item.imdb === 'string' && /^(10\.0|[0-9]\.[0-9])$/.test(item.imdb) ? item.imdb : '';
    var tmdb = typeof item.rating === 'number' && item.rating > 0 ? item.rating.toFixed(1) : '';
    if (rt === null && !imdb && !tmdb) return null;
    var box = el('span', 'watch-card__scores');
    function score(cls, iconName, said, value) {
      var node = box.appendChild(el('span', cls));
      node.appendChild(window.MM.dom.icon(iconName));
      node.appendChild(el('span', 'sr-only', said + ' '));
      node.appendChild(document.createTextNode(value));
    }
    if (rt !== null) {
      var fresh = rt >= 60;
      score('watch-score watch-score--rt ' + (fresh ? 'is-fresh' : 'is-rotten'), fresh ? 'i-tomato' : 'i-splat', 'Rotten Tomatoes', rt + '%');
    }
    if (imdb || tmdb) score('watch-score', 'i-star', imdb ? 'IMDb' : 'TMDB', imdb || tmdb);
    return box;
  }

  /* Which of six tints a title's stand-in takes, the same as _watch_card.html's tint(): a hash of
     its letters, so it keeps one tint wherever it is drawn. */
  var TINT_LETTERS = ' 0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ';
  function tint(title) {
    var h = 0;
    Array.from(String(title || '')).forEach(function (c) { h = (h * 31 + TINT_LETTERS.indexOf(c) + 2) % 9973; });
    return String(h % 6);
  }

  /* Whether a title is a show, by its kind, its ref or its library media type: the same
     rule as _watch_card.html's tv_mark(). */
  function isTv(item) {
    return /^(show|season|episode)$/.test(item.kind || '') || /^(show|tmdb-tv)-/.test(item.ref || '') ||
      /^(tv|show|series|season|tv_season|anime_season)$/.test(item.media_type || '');
  }

  /* Readies *box* to stand in for *item*'s picture: with none (*src* empty), or once it fails
     (broken-poster.js), it is a gradient in the title's tint with a glyph of its kind. */
  function standIn(box, item, src) {
    box.setAttribute('data-tint', tint(item.title));
    if (isTv(item)) box.setAttribute('data-tv', '');
    else box.removeAttribute('data-tv');
    if (src) box.removeAttribute('data-noart');
    else box.setAttribute('data-noart', '');
    return box;
  }

  /* A card's empty poster, the markup of _watch_card.html's. */
  function posterBox(item) {
    return standIn(el('span', 'watch-card__poster'), item, safePath(item.poster_url));
  }

  /* Give a card its mark, its thumb and its eye, the markup of _watch_card.html's tools(). */
  function addMarks(card, poster, item) {
    var mark = markOf(item);
    var ref = tmdbRef(item);
    if (!mark) return;
    var sub = card.querySelector('.watch-card__sub');
    if (sub) caption(sub, sub.textContent);
    card.setAttribute('data-mark', mark);
    if (item.watched) poster.appendChild(watchedBadge());
    if (ref) {
      card.setAttribute('data-tmdb-ref', ref);
      if (item.level) card.setAttribute('data-level', String(Number(item.level)));
      var thumb = addTool(card, item.title, 'thumb', 'Rate ' + item.title, null);
      thumb.setAttribute('data-card-rate', '');
      thumb.setAttribute('aria-expanded', 'false');
    }
    eyeFor(addTool(card, item.title, 'eye', markLabel(mark), 'i-eye'), mark, !!item.watched);
  }

  /* A card's buttons under its poster are one Tab stop, the first drawn (watch/card-tools.js), which
     the arrow keys move from. */
  var TOOL_STOP = '.card-tool:not([tabindex="-1"])';

  /* One of them, put before those it has, and so their Tab stop: the first given, the thumb where
     there is one, stands at the end. */
  function addTool(card, title, kind, label, iconName) {
    var tools = card.querySelector('.card-tools');
    if (!tools) {
      tools = el('div', 'card-tools');
      tools.setAttribute('role', 'toolbar');
      tools.setAttribute('aria-label', title);
      card.insertBefore(tools, card.querySelector('.watch-keep'));
    }
    var b = el('button', 'card-tool card-tool--' + kind);
    b.type = 'button';
    b.setAttribute('aria-label', label);
    toArray(tools.children).forEach(function (n) { n.setAttribute('tabindex', '-1'); });
    if (iconName) b.appendChild(window.MM.dom.icon(iconName));
    if (kind === 'thumb') tools.classList.add('has-thumb');
    tools.insertBefore(b, tools.firstChild);
    card.classList.add('has-tools');
    card.classList.toggle('has-tool-row', !tools.classList.contains('has-thumb') && tools.children.length > 1);
    card.classList.toggle('has-three-tools', tools.children.length > 2);
    return b;
  }

  /* What an admin can do of a title of All titles. */
  function addMore(card, title) {
    var b = addTool(card, title, 'more', 'More for ' + title, 'i-ellipsis');
    b.setAttribute('data-watch-more', '');
    b.setAttribute('aria-haspopup', 'menu');
    b.setAttribute('aria-expanded', 'false');
  }

  function eyeFor(button, mark, watched) {
    button.setAttribute('data-mark-toggle', mark);
    button.setAttribute('aria-pressed', watched ? 'true' : 'false');
    button.setAttribute('title', markAction(watched));
  }

  /* What of a card takes the focus: *selector*'s button of it, where that shows, or its buttons' Tab
     stop, or its link. */
  function controlIn(card, selector) {
    return toArray(card.querySelectorAll(selector)).concat(toArray(card.querySelectorAll(TOOL_STOP)), toArray(card.querySelectorAll('.watch-card__link')))
      .filter(function (n) { return n.getClientRects().length > 0 && !n.closest('.card-over'); })[0] || null;
  }

  function markAction(watched) { return watched ? 'Mark as not watched' : 'Mark as watched'; }

  function toggle(className, mark, watched, label, name) {
    var b = el('button', className);
    b.type = 'button';
    b.setAttribute('data-mark-toggle', mark);
    b.setAttribute('data-mark-name', name);
    b.setAttribute('aria-pressed', watched ? 'true' : 'false');
    b.setAttribute('aria-label', label);
    return b;
  }

  /* The marks of a title's page, one look for all: an eye or an empty ring that asks, and a check
     that draws itself in once watched. Each has a tip, as the rating thumbs do, with its words for
     either state; which shows follows aria-pressed, however it changes. */
  var UNMARK_TIP = 'Watched · Mark as not watched';

  function markOn(className, mark, watched, label, name, tip) {
    var b = toggle('mk ' + className, mark, watched, label, name);
    var t = el('span', 'mk-tip' + (tip[2] ? ' mk-tip--end' : ''));
    t.setAttribute('aria-hidden', 'true');
    t.appendChild(el('span', 'mk-tip__off', tip[0]));
    t.appendChild(el('span', 'mk-tip__on', tip[1]));
    // Just pressed, the toast says what was done; the tip waits until the pointer leaves, or with no
    // pointer on it the focus. The page drawn again under the pointer takes the focus from it in Chromium.
    var over = false;
    b.addEventListener('click', function () {
      b.classList.add('is-said');
      b.style.removeProperty('--delay'); // a press changes it at once, whatever came down the page before
    });
    b.addEventListener('mouseenter', function () { over = true; });
    b.addEventListener('mouseleave', function () {
      over = false;
      b.classList.remove('is-said');
    });
    b.addEventListener('blur', function () { if (!over) b.classList.remove('is-said'); });
    b.appendChild(t);
    return b;
  }

  function drawnCheck() { return window.MM.dom.icon('i-check-draw', 'mk-check'); }

  /* The title's: a round button whose eye turns into the check. */
  function markButton(mark, watched, name, label) {
    var b = markOn('btn btn--lg watch-btn--grey mk-title', mark, watched, label, name, [label, UNMARK_TIP]);
    var face = b.appendChild(el('span', 'mk-title__face'));
    face.appendChild(window.MM.dom.icon('i-eye', 'mk-eye'));
    face.appendChild(drawnCheck());
    return b;
  }

  /* A season's: quiet words on its line of facts, which say what it is once watched. */
  function markWords(mark, watched, name, episodes) {
    var b = markOn('mk-season', mark, watched, 'Mark ' + name + ' as watched', name,
      [episodes > 1 ? 'Mark all ' + episodes + ' episodes as watched' : 'Mark season as watched', 'Mark season as not watched', true]);
    var face = b.appendChild(el('span', 'mk-season__ico'));
    face.appendChild(window.MM.dom.icon('i-eye', 'mk-eye'));
    face.appendChild(drawnCheck());
    b.appendChild(el('span', 'mk-season__off', 'Mark season watched'));
    b.appendChild(el('span', 'mk-season__on', 'Season watched'));
    return b;
  }

  /* Beside the marks of a title page: an episode's row steps back once it is watched, and a
     season's pill takes a check, each saying so to a screen reader. */
  function rowWatched(row, watched) {
    var a = row.querySelector('.watch-ep');
    var title = a && a.querySelector('.watch-ep__title');
    if (!title) return;
    a.classList.toggle('watch-ep--watched', watched);
    var said = title.querySelector('.sr-only');
    if (watched && !said) title.appendChild(el('span', 'sr-only', ', watched'));
    else if (!watched && said) said.remove();
  }

  function pillWatched(pill, watched) {
    var check = pill.querySelector('.watch-pill__mark');
    if (watched && !check) {
      pill.setAttribute('aria-label', pill.textContent + ', watched');
      pill.appendChild(window.MM.dom.icon('i-check-draw', 'watch-pill__mark'));
    } else if (!watched && check) {
      check.remove();
      pill.removeAttribute('aria-label');
    }
  }

  /* The season pills mark *b* covers: a show's, all of them; a season's, its own. */
  function pillsOf(b) {
    var mark = b.getAttribute('data-mark-toggle') || '';
    var ttl = b.closest('.ttl');
    if (!ttl || !/^(show|season)\//.test(mark)) return [];
    return toArray(ttl.querySelectorAll('.watch-pill')).filter(function (p) {
      return /^show\//.test(mark) || p.getAttribute('data-season-mark') === mark;
    });
  }

  /* An episode's: an empty ring, filled with the check once watched. */
  function markToggle(mark, watched, name) {
    var b = markOn('mk-ep', mark, watched, 'Mark ' + name + ' as watched', name, ['Mark as watched', UNMARK_TIP, true]);
    b.appendChild(el('span', 'mk-ep__ring')).appendChild(drawnCheck());
    return b;
  }

  var PULL_PX = 120; // pulled this far down, a sheet closes
  var RELEASE_MS = 80; // a flick is the speed over this last while
  var FLICK_PX_MS = 0.6; // or flicked down this fast, from 30 px on
  var GIVE_PX = 36; // pulled up, a sheet gives less the further it goes, and never this far

  /* Phones: a sheet pulled down by a handle, or by its content scrolled to the top, follows the
     finger; past a point, or flicked, it closes, else it goes back. Pulled up, it gives a little.
     o: panel (what moves), veil (what fades as it goes), handles, area (the content), on() (it can
     be pulled now), top(node) (what a touch on *node* scrolls in, which must be at its top with all
     between, or null where no pull starts there) and close(). With hold, a sheet that closes is
     left where it was let go, for its own close to take it on from there and put it back. */
  function sheetPull(o) {
    var pull = null;
    function drag(by, t) {
      pull.by = by;
      // Only the last moments tell how fast it is let go.
      pull.seen.push({ by: by, t: t });
      while (pull.seen.length > 2 && t - pull.seen[0].t > RELEASE_MS) pull.seen.shift();
      // Pulled up, it gives as a rubber band does: at first about half the way, then ever less.
      var give = by < 0 ? -GIVE_PX * (1 - 1 / (1 - by * 0.55 / GIVE_PX)) : by;
      o.panel.style.transform = 'translateY(' + Math.round(give) + 'px)';
      // Over what is in sight: a sheet taller than the screen fades as fast as one that fits it.
      var tall = Math.min(o.panel.offsetHeight || 1, window.innerHeight || Infinity);
      if (o.veil) o.veil.style.opacity = String(Math.max(0, Math.min(1, 1 - by / tall)));
    }
    function letGo(ended, t) {
      var by = pull.by;
      var from = pull.seen[0];
      var last = pull.seen[pull.seen.length - 1];
      // Over the last moments, so a slow pull ending in a flick is a flick, and one that stopped is not.
      var speed = from === last ? by / Math.max(1, t - pull.t)
        : t - last.t > RELEASE_MS ? 0 : (last.by - from.by) / Math.max(1, last.t - from.t);
      var shut = ended && (by > PULL_PX || (by > 30 && speed > FLICK_PX_MS));
      pull = null;
      o.panel.classList.remove('is-dragged');
      if (!shut || !o.hold) {
        if (o.veil) o.veil.style.opacity = '';
        o.panel.style.transform = '';
      }
      if (shut && o.hold) {
        // It carries on at the speed it was let go with, then eases to a stop: the curve starts as steep as
        // that speed, and the time is what the way left takes at it, kept between a flick and a slow close.
        var left = Math.max(0, (window.innerHeight || 800) - by);
        var ms = Math.min(420, Math.max(120, left / Math.max(speed, 0.5)));
        var slope = Math.min(3, speed * ms / Math.max(left, 1));
        o.panel.style.setProperty('--pull-ms', Math.round(ms) + 'ms');
        o.panel.style.setProperty('--pull-ease', 'cubic-bezier(.3,' + (0.3 * slope).toFixed(3) + ',.4,1)');
      }
      if (shut) o.close();
    }
    function onDown(e) {
      if (!o.on() || e.button || (e.target.closest && e.target.closest('button'))) return;
      pull = { id: e.pointerId, y: e.clientY, t: e.timeStamp, by: 0, seen: [{ by: 0, t: e.timeStamp }] };
      if (e.currentTarget.setPointerCapture) e.currentTarget.setPointerCapture(e.pointerId);
      o.panel.classList.add('is-dragged');
    }
    function onMove(e) {
      if (pull && e.pointerId === pull.id) drag(e.clientY - pull.y, e.timeStamp);
    }
    function onUp(e) {
      if (pull && e.pointerId === pull.id) letGo(e.type === 'pointerup', e.timeStamp);
    }
    o.handles.forEach(function (h) {
      if (!h) return;
      h.addEventListener('pointerdown', onDown);
      h.addEventListener('pointermove', onMove);
      h.addEventListener('pointerup', onUp);
      h.addEventListener('pointercancel', onUp);
      h.addEventListener('lostpointercapture', onUp);
    });

    // The content scrolls under a finger, so its pull is followed by touch: it is the sheet's only once
    // the finger has gone down far enough from content at its top, more down than sideways.
    var tug = null;
    function scrolled(from, top) {
      for (var n = from; n && n !== top.parentNode; n = n.parentNode) if (n.scrollTop > 0) return true;
      return false;
    }
    o.area.addEventListener('touchstart', function (e) {
      tug = null;
      if (!o.on() || pull || e.touches.length !== 1) return;
      var top = o.top(e.target);
      if (!top || scrolled(e.target, top) || e.target.closest('input, textarea, select, [contenteditable], [role="application"]')) return;
      tug = { top: top, at: e.target, x: e.touches[0].clientX, y: e.touches[0].clientY };
    }, { passive: true });
    o.area.addEventListener('touchmove', function (e) {
      if (!tug) return;
      var t = e.touches[0];
      var dy = t.clientY - tug.y;
      var dx = Math.abs(t.clientX - tug.x);
      if (!pull) {
        if (Math.abs(dy) < 8 && dx < 8) return;
        if (scrolled(tug.at, tug.top) || dx > dy) { tug = null; return; }
        pull = { id: 'touch', y: tug.y, t: e.timeStamp, by: 0, seen: [] };
        o.panel.classList.add('is-dragged');
      }
      e.preventDefault();
      drag(Math.max(0, dy), e.timeStamp);
    }, { passive: false });
    function touchEnd(e) {
      var mine = tug && pull && pull.id === 'touch';
      tug = null;
      if (mine) letGo(e.type === 'touchend', e.timeStamp);
    }
    o.area.addEventListener('touchend', touchEnd);
    o.area.addEventListener('touchcancel', touchEnd);
  }

  /* "Season 2", "Seasons 2–3", "Seasons 1–2, 5": the season numbers *numbers*, in runs. */
  function seasonsText(numbers) {
    var list = numbers.slice().sort(function (a, b) { return a - b; });
    if (!list.length) return '';
    var runs = [];
    list.forEach(function (n) {
      var last = runs[runs.length - 1];
      if (last && n === last[1] + 1) last[1] = n;
      else if (!last || n !== last[1]) runs.push([n, n]);
    });
    var said = runs.map(function (r) { return r[0] === r[1] ? String(r[0]) : r[0] + '–' + r[1]; }).join(', ');
    return (list.length === 1 || (runs.length === 1 && runs[0][0] === runs[0][1]) ? 'Season ' : 'Seasons ') + said;
  }

  /* ── Evicted, and the way back ──
     The markup of _watch_card.html's again_button. One set of words on every card: Download again,
     Queued (at once, on the press), Downloading N% (the button filling), Ready, then Play. The
     picture's colour rises from the foot as it downloads (--got); its Evicted mark stays until Ready.
     Where each title has got is kept here, by its request, so a card drawn again takes it up. */

  var FOLLOW_MS = 3000; // how often the titles on their way back are asked after
  var FOLLOW_IDLE_MS = 15000; // and once the last was asked for longer ago than FOLLOW_FAST_MS
  var FOLLOW_FAST_MS = 5 * 60 * 1000; // how long a title asked for again is asked after often: one may never come
  var PLAY_MS = 1300; // Ready stands this long before the button becomes Play
  var FOLLOW_STOP_MS = 60 * 60 * 1000; // a title unchanged this long is no longer asked after, until the page is seen or touched
  // arriving: Radarr or Sonarr has the file and the library is yet to hold it.
  var STEPS = ['evicted', 'queued', 'downloading', 'arriving', 'ready', 'play'];
  var READY = STEPS.indexOf('ready');
  var ways = Object.create(null); // where each title asked for again has got, by againKey()
  var following = null;
  var askedAt = 0;

  function againKey(req) {
    var b = (req && req.body) || {};
    return (b.media_type === 'tv' ? 'tv:' : 'movie:') + b.tmdb_id + (b.monitored_seasons ? ':' + b.monitored_seasons.join(',') : '');
  }

  function requestOf(button) {
    try { return JSON.parse(button.getAttribute('data-watch-again')); } catch (e) { return null; }
  }

  function againButtons(key) {
    return toArray(document.querySelectorAll('[data-watch-again]')).filter(function (b) { return againKey(requestOf(b)) === key; });
  }

  /* The button's words, as its step says them. */
  function againWords(step, pct) {
    var say = el('span', 'watch-again__say');
    var look = { evicted: 'i-download', queued: 'i-clock', arriving: 'i-clock', ready: 'i-check', play: 'i-play' }[step];
    if (look) say.appendChild(window.MM.dom.icon(look));
    if (step === 'downloading') {
      say.appendChild(document.createTextNode('Downloading '));
      say.appendChild(el('span', 'watch-again__pct', pct + '%'));
    } else {
      say.appendChild(el('span', '', { evicted: 'Download again', queued: 'Queued', arriving: 'Almost ready', ready: 'Ready', play: 'Play', gone: 'Unavailable' }[step]));
    }
    return say;
  }

  /* The old words fade up and out where they stood, and the new ones rise in once they are gone. */
  function sayAgain(button, step, pct, now) {
    var old = button.querySelector('.watch-again__say:not(.is-ghost)');
    if (old && step === 'downloading' && button.getAttribute('data-again-step') === 'downloading') {
      var figure = old.querySelector('.watch-again__pct');
      if (figure) { figure.textContent = pct + '%'; return; }
    }
    var fresh = againWords(step, pct);
    if (!old) { button.appendChild(fresh); return; }
    old.replaceWith(fresh);
    if (now || reduceMotion() || !fresh.animate) return;
    var ms = tokenMs('--dur', 200);
    var ease = token('--ease-out', 'ease-out');
    old.classList.add('is-ghost');
    old.setAttribute('aria-hidden', 'true');
    button.appendChild(old);
    fresh.animate([{ opacity: 0, transform: 'translateY(3px)' }, { opacity: 1, transform: 'none' }], { duration: ms * 0.8, delay: ms * 0.5, easing: ease, fill: 'backwards' });
    old.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-3px)' }], { duration: ms * 0.5, easing: ease, fill: 'forwards' })
      .onfinish = function () { old.remove(); };
  }

  /* Draw *button*, and the card it is on, at *step*; *now*: at once, as a card is drawn. */
  function paintAgain(button, step, pct, now) {
    var name = button.getAttribute('data-again-title') || '';
    var was = button.getAttribute('data-again-step');
    if (was === step && (step !== 'downloading' || button.getAttribute('data-again-pct') === String(pct)) && !now) return;
    sayAgain(button, step, pct, now || was === null);
    STEPS.forEach(function (s) { button.classList.toggle('is-' + s, s === step && s !== 'evicted'); });
    // Almost ready looks as a download that is whole.
    if (step === 'arriving') button.classList.add('is-downloading');
    button.setAttribute('data-again-step', step);
    if (step === 'downloading') {
      button.setAttribute('data-again-pct', String(pct));
      button.style.setProperty('--got', pct / 100);
    } else if (step === 'arriving') {
      button.removeAttribute('data-again-pct');
      button.style.setProperty('--got', 1);
    } else {
      button.removeAttribute('data-again-pct');
      button.style.removeProperty('--got');
    }
    if (step === 'evicted' || step === 'play') button.removeAttribute('aria-disabled');
    else button.setAttribute('aria-disabled', 'true');
    button.setAttribute('aria-label', step === 'evicted' ? 'Download ' + name + ' again' : step === 'play' ? 'Play ' + name
      : name + ': ' + (step === 'downloading' ? 'Downloading ' + pct + '%' : step === 'queued' ? 'Queued' : step === 'arriving' ? 'Almost ready' : step === 'gone' ? 'Unavailable' : 'Ready'));
    var card = button.closest('.watch-card');
    if (!card) return;
    var art = card.querySelector('.watch-art');
    var got = step === 'downloading' ? pct / 100 : step === 'arriving' ? 0.99 : STEPS.indexOf(step) >= READY ? 1 : 0;
    if (art) {
      art.classList.toggle('is-settling', step === 'ready' && !now);
      art.classList.toggle('is-back', got >= 1);
      art.style.setProperty('--got', got);
    }
    if (got < 1) return;
    toArray(card.querySelectorAll('.watch-badge--evicted')).forEach(function (badge) {
      if (now || reduceMotion() || !badge.animate) { badge.remove(); return; }
      badge.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-4px) scale(.94)' }],
        { duration: tokenMs('--dur', 200) + 60, easing: token('--ease-out', 'ease-out'), fill: 'forwards' }).onfinish = function () { badge.remove(); };
    });
    var sub = card.querySelector('.watch-card__sub');
    if (sub && card.closest('.watch-all') && sub.textContent !== 'Arrived just now') sub.textContent = 'Arrived just now';
  }

  function paintWay(key, now) {
    var way = ways[key];
    againButtons(key).forEach(function (b) { paintAgain(b, way ? way.step : 'evicted', way ? way.pct : null, now); });
  }

  /* Move a title on to *step*, never back. */
  function stepTo(key, step, pct) {
    var way = ways[key];
    if (!way || STEPS.indexOf(step) < STEPS.indexOf(way.step) || (step === way.step && pct === way.pct)) return;
    way.step = step;
    way.changed = Date.now();
    way.pct = step === 'downloading' ? Math.max(1, Math.min(100, pct || 1)) : null;
    paintWay(key, false);
    if (step !== 'ready') return;
    toast(way.title + ' is ready to watch.', { variant: 'success' });
    setTimeout(function () { stepTo(key, 'play'); }, PLAY_MS);
  }

  /* Of the downloads, the one of the title asked for by *req*: a film by its TMDB id, a show by its name. */
  function downloadOf(downloads, req) {
    var b = req.body || {};
    return downloads.filter(function (d) {
      if (b.media_type !== 'tv') return d.tmdb_id === b.tmdb_id || d.title_ref === 'tmdb-movie-' + b.tmdb_id;
      return d.title_ref === 'tmdb-tv-' + b.tmdb_id || ((d.media_type === 'series' || d.media_type === 'tv') && d.title === b.title);
    })[0];
  }

  /* The address that asks the server after the titles of *reqs* at once, by their TMDB ids. */
  function againUrl(reqs) {
    var ids = { movie: [], show: [], tvdb: [] };
    reqs.forEach(function (req) {
      var b = req.body || {};
      var list = ids[b.media_type === 'tv' ? 'show' : 'movie'];
      if (b.tmdb_id && list.indexOf(b.tmdb_id) < 0) list.push(b.tmdb_id);
      // A season is evicted under the show's TVDB id where Sonarr's cache cannot name it from the TMDB one.
      if (b.media_type === 'tv' && req.tvdb_id && ids.tvdb.indexOf(req.tvdb_id) < 0) ids.tvdb.push(req.tvdb_id);
    });
    return '/api/watch/again?' + Object.keys(ids).filter(function (k) { return ids[k].length; })
      .map(function (k) { return k + '=' + ids[k].join(','); }).join('&');
  }

  /* Of the evicted films and seasons the server named, those of the title asked for by *req*:
     a film by its TMDB id, a show's seasons by its TMDB id and the seasons asked for. */
  function stillEvicted(titles, req) {
    var b = req.body || {};
    var tv = b.media_type === 'tv';
    return titles.filter(function (t) {
      var ofShow = t.tmdb_id === b.tmdb_id || (tv && req.tvdb_id && t.tvdb_id === req.tvdb_id);
      if (!ofShow || (t.season === null || t.season === undefined) === tv) return false;
      return !tv || !b.monitored_seasons || b.monitored_seasons.indexOf(t.season) >= 0;
    });
  }

  function followed() {
    return Object.keys(ways).filter(function (k) { return ways[k].asked && STEPS.indexOf(ways[k].step) < READY; });
  }

  /* Ask where each title asked for has got: the server names those still evicted with each one's
     step, so one it no longer names is back, and one an admin has deleted since as gone; the
     downloads say how far one has come where the step does not. Of a show, the season least far
     on speaks for it. */
  function follow() {
    following = null;
    var keys = followed();
    if (!keys.length) return;
    askedAt = Date.now();
    var downloads = window.MM.api.get('/api/downloads').then(function (d) { return [d.hero].concat(d.queue || []).filter(Boolean); }, function () { return []; });
    var asked = window.MM.api.get(againUrl(keys.map(function (k) { return ways[k].request; })));
    Promise.all([asked, downloads]).then(function (got) {
      keys.forEach(function (k) {
        var req = ways[k].request;
        var named = stillEvicted(got[0].titles || [], req);
        var left = named.filter(function (t) { return t.step !== 'gone'; });
        // Deleted since, it is not coming back: an admin may press again; anyone else is told it is gone.
        if (!left.length && named.length) {
          if (isAdmin()) delete ways[k];
          else ways[k] = { step: 'gone', pct: null, title: ways[k].title, asked: false, request: req, since: ways[k].since, changed: Date.now() };
          paintWay(k, false);
          return;
        }
        // A show Sonarr's cache could not name is not known to be back, only not named.
        if (!left.length && (got[0].unresolved || []).indexOf((req.body || {}).tmdb_id) >= 0 && (req.body || {}).media_type === 'tv') return;
        if (!left.length) { stepTo(k, 'ready'); return; }
        var slowest = left.reduce(function (a, t) {
          var by = STEPS.indexOf(t.step) - STEPS.indexOf(a.step);
          return by < 0 || (by === 0 && (t.pct || 0) < (a.pct || 0)) ? t : a;
        });
        var d = downloadOf(got[1], req);
        if (slowest.step === 'downloading' || slowest.step === 'arriving') stepTo(k, slowest.step, slowest.pct);
        else if (d && d.state === 'downloading' && d.progress >= 1) stepTo(k, 'downloading', Math.round(d.progress));
      });
    }, function () {}).then(followLater);
  }

  function followLater() {
    if (following || document.hidden) return;
    var now = Date.now();
    // Nothing has changed for an hour: not asked after again until the page is seen or touched.
    if (!followed().some(function (k) { return now - ways[k].changed < FOLLOW_STOP_MS; })) return;
    var fast = followed().some(function (k) { return now - ways[k].since < FOLLOW_FAST_MS; });
    following = setTimeout(follow, fast ? FOLLOW_MS : FOLLOW_IDLE_MS);
  }

  // Not asked after while the page is hidden; shown again, asked after at once.
  document.addEventListener('visibilitychange', function () {
    clearTimeout(following);
    following = null;
    if (!document.hidden) follow();
  });

  function touched() {
    if (!following && Date.now() - askedAt > FOLLOW_IDLE_MS) follow();
  }
  document.addEventListener('pointerdown', touched, { passive: true });
  document.addEventListener('keydown', touched, { passive: true });

  function askAgain(button) {
    var req = requestOf(button);
    var key = againKey(req);
    var way = ways[key];
    if (way && way.step === 'play') {
      var link = button.closest('.watch-card').querySelector('.watch-card__link');
      if (link) link.click();
      return;
    }
    if (way || !req || !safePath(req.url)) return;
    var name = button.getAttribute('data-again-title') || '';
    ways[key] = { step: 'queued', pct: null, title: name, asked: false, request: req, since: Date.now(), changed: Date.now() };
    paintWay(key, false);
    toastQueuedAgainAsking(name);
    window.MM.api.post(req.url, req.body).then(function () {
      ways[key].asked = true;
      followLater();
    }, function (err) {
      delete ways[key];
      paintWay(key, false);
      if (window.UIFeedback) window.UIFeedback.error(window.MM.api.messageOf(err, 'Couldn’t download ' + name + ' again. Try again.'));
    });
  }

  document.addEventListener('click', function (e) {
    var button = e.target.closest && e.target.closest('[data-watch-again]');
    if (!button) return;
    e.preventDefault();
    askAgain(button);
  });

  /* Take up where a card the server drew says its title has got. */
  function adoptAgain(button) {
    var key = againKey(requestOf(button));
    var step = button.getAttribute('data-again-step');
    if (!ways[key] && STEPS.indexOf(step) > 0) {
      ways[key] = { step: step, pct: Number(button.getAttribute('data-again-pct')) || null, title: button.getAttribute('data-again-title') || '', asked: true, request: requestOf(button), since: Date.now(), changed: Date.now() };
      if (step === 'ready') setTimeout(function () { stepTo(key, 'play'); }, PLAY_MS);
      else followLater();
    }
    if (ways[key]) paintAgain(button, ways[key].step, ways[key].pct, true);
  }

  /* Mark *card*, built for the evicted title *item*: its picture drained, the Evicted mark, and
     Download again where it can be asked for. */
  function evicted(card, item) {
    var e = item.evicted;
    var poster = card.querySelector('.watch-card__poster');
    card.classList.add('watch-card--evicted');
    poster.classList.add('watch-art');
    poster.style.setProperty('--got', 0);
    var img = poster.querySelector('img');
    if (img) {
      var fill = img.cloneNode(false);
      fill.classList.add('watch-art__fill');
      fill.setAttribute('aria-hidden', 'true');
      img.after(fill);
    }
    var badge = el('span', 'watch-badge watch-badge--state watch-badge--evicted');
    badge.appendChild(window.MM.dom.icon('i-eject'));
    badge.appendChild(document.createTextNode('Evicted'));
    poster.appendChild(badge);
    if (!e.request) return card;
    var button = el('button', 'watch-again');
    button.type = 'button';
    button.setAttribute('data-watch-again', JSON.stringify(e.request));
    button.setAttribute('data-again-title', item.title || '');
    if (e.step !== 'evicted') button.setAttribute('data-again-step', e.step);
    if (e.pct) button.setAttribute('data-again-pct', String(e.pct));
    var filler = el('i', 'watch-again__fill');
    filler.setAttribute('aria-hidden', 'true');
    button.appendChild(filler);
    card.appendChild(button);
    var key = againKey(e.request);
    if (!ways[key] && e.step !== 'evicted') adoptAgain(button);
    else paintAgain(button, ways[key] ? ways[key].step : 'evicted', ways[key] ? ways[key].pct : null, true);
    return card;
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { toArray(document.querySelectorAll('[data-watch-again]')).forEach(adoptAgain); });
  } else toArray(document.querySelectorAll('[data-watch-again]')).forEach(adoptAgain);

  window.MMWatch = window.MMWatch || {};
  window.MMWatch.core = {
    evicted: evicted,
    seasonsText: seasonsText,
    sheetPull: sheetPull,
    markOf: markOf,
    caption: caption,
    watchedBadge: watchedBadge,
    scores: scores,
    posterBox: posterBox,
    standIn: standIn,
    isTv: isTv,
    tint: tint,
    addMarks: addMarks,
    addMore: addMore,
    controlIn: controlIn,
    TOOL_STOP: TOOL_STOP,
    markLabel: markLabel,
    markAction: markAction,
    markToggle: markToggle,
    markButton: markButton,
    markWords: markWords,
    rowWatched: rowWatched,
    pillWatched: pillWatched,
    pillsOf: pillsOf,
    byId: byId,
    el: el,
    aiLabel: aiLabel,
    sparkle: sparkle,
    toArray: toArray,
    plural: plural,
    posterTitle: posterTitle,
    stateBadge: stateBadge,
    copy: copy,
    safePath: safePath,
    posterAt: posterAt,
    cardPoster: cardPoster,
    toast: toast,
    mailLine: mailLine,
    settingsUrl: SETTINGS_URL,
    toastQueuedAgain: toastQueuedAgain,
    toastQueuedAgainAsking: toastQueuedAgainAsking,
    queuedAgainOpts: queuedAgainOpts,
    viewerRefusal: viewerRefusal,
    reduceMotion: reduceMotion,
    coarsePointer: coarsePointer,
    token: token,
    tokenMs: tokenMs,
    fadeIn: fadeIn,
    cardExit: cardExit,
    clearArea: clearArea,
    focusSoftly: focusSoftly,
    drawTools: drawTools,
    spareFocus: spareFocus,
    swap: swap,
    flip: flip
  };
})();
