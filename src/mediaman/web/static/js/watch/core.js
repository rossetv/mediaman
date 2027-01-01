/* Watch: helpers the other modules under watch/ share, on window.MMWatch.core.
 * Load this first.
 */
(function () {
  'use strict';

  function byId(id) { return document.getElementById(id); }

  /* What the server wrote into the page, or nothing. */
  function pageData() {
    var island = byId('watch-page-data');
    try { return JSON.parse(island ? island.textContent : '{}') || {}; } catch (e) { return {}; }
  }

  /* The titles in Up next at the foot of the lead on show; a lead on its way out is inert. */
  function atFoot() {
    return toArray(document.querySelectorAll('.watch-banner:not([inert]) [data-lead-dismiss]'))
      .map(function (card) { return card.getAttribute('data-lead-dismiss'); });
  }

  /* What stands at the top of the page, for the query of an ask that leaves it out: the titles
     in Up next at the foot of the lead on show, or with none, those the page came with under
     Just added. The server cannot tell, as the page asks Plex. */
  function atTop() {
    var data = pageData();
    var name = 'up_next';
    var refs = atFoot();
    if (!refs.length && data.just_added) {
      name = 'arrived';
      refs = data.up_next || [];
    }
    return refs.map(function (ref) { return '&' + name + '=' + encodeURIComponent(ref); }).join('');
  }

  /* A line of a skeleton, *width* wide. */
  function skelLine(width) {
    var line = el('span', 'skel skel--line');
    line.style.width = width;
    return line;
  }

  var el = window.MM.dom.el;

  function toArray(list) { return Array.prototype.slice.call(list); }

  /* "1 season", "3 seasons": *many* is the word for more than one, where it is not *one* and an s. */
  function plural(n, one, many) { n = Number(n || 0); return n.toLocaleString('en-GB') + ' ' + (n === 1 ? one : many || one + 's'); }

  /* A card's title, a box for each word, as _watch_card.html draws it: a line breaks only
     between words, and a word wider than the card ends in an ellipsis. */
  function posterTitle(text) {
    var title = el('span', 'watch-card__title');
    String(text || '').trim().split(/\s+/).forEach(function (word, i) {
      if (!word) return;
      if (i) title.appendChild(document.createTextNode(' '));
      title.appendChild(el('span', 'watch-card__word', word));
    });
    return title;
  }

  /* What stands under a card's poster, in _watch_card.html's order: title, caption, scores. */
  function cardWords(card, link, item, caption) {
    link.appendChild(posterTitle(item.title));
    link.appendChild(caption);
    var box = scores(item);
    if (!box) return;
    link.appendChild(box);
    card.classList.add('has-scores');
  }

  /* The download state on a poster, or null when the title can be downloaded. *inLibrary* counts
     as Ready where nothing is downloading or wrong with it. *says* is what the title's own page says of
     one on its way, {text, icon, stuck}: stuck, only an admin can put it right. */
  function stateBadge(state, pct, inLibrary, says) {
    var look;
    var kind;
    var text;
    var said = '';
    // All of it is in and still in the queue: the import is all that is left.
    if (window.MM.downloading.importing(state, pct)) {
      look = 'i-arrow-down';
      kind = 'downloading';
      text = 'Almost ready';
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
    } else if (state === 'searching') {
      look = 'i-magnifying-glass';
      kind = 'queued';
      text = window.MM.downloading.label.searching;
    } else if (state === 'waiting_for_space') {
      look = 'i-clock';
      kind = 'queued';
      text = window.MM.downloading.label.waiting_for_space;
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
    // How far it got is no news of one that stands still.
    if (says && said && /^(\d+% · )?On hold$/.test(says.text)) {
      said = '';
      text = pct + '% · On hold';
    }
    // In place for the downloader, and not listed by Plex yet, it is not ready.
    if (says && says.text && !said && text.indexOf('% · ') < 0 && !(kind === 'in' && inLibrary)) {
      if (kind === 'in') kind = 'queued';
      text = says.text;
      look = says.icon || look;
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

  /* A delete's answer is the server's own words, up long enough to read: what went, what stayed
     and why one was refused. */
  /* *say*: writes why it was refused where the delete was pressed, false where that is not on show. */
  function tellDelete(message, variant, say) {
    if (variant === 'error' && say && say(message)) return;
    toast(message, { variant: variant, duration: 8000 });
  }

  function sayDeleted(title, data) {
    tellDelete((data && data.message) || 'Deleted ' + title + '.', 'success');
  }

  /* What went wrong before is done with once a dialog opens, and would lie over it. */
  function clearErrors() { window.MM.dom.qa('.ui-toast--error:not(.is-leaving)').forEach(function (node) { window.UIFeedback.dismiss(node); }); }

  /* *seasons*: how many of them were to go together; *say*: as tellDelete's. */
  function sayNotDeleted(title, err, seasons, say) {
    var went = ((err && err.data && err.data.deleted) || []).length;
    if (went) {
      return tellDelete((went === seasons ? title + ' was deleted, but the server then reported a problem. '
        : 'Only part of ' + title + ' was deleted: ' + went + ' of ' + seasons + ' seasons. ') + window.MM.api.messageOf(err, 'Try again.'), 'error', say);
    }
    if (err && err.error === 'already_deleted') {
      return tellDelete(seasons > 1 ? 'Part or all of ' + title + ' was already deleted. Nothing was deleted now.' : title + ' was already deleted.', 'info');
    }
    if (err && err.error === 'not_in_library') {
      return tellDelete(seasons > 1 ? 'Part or all of ' + title + ' is no longer in the library. Nothing was deleted.' : title + ' is no longer in the library.', 'info');
    }
    if (err && err.error === 'already_deleting') return tellDelete(title + ' is being deleted.', 'info');
    var why = window.MM.api.messageOf(err, '');
    tellDelete(why ? title + ': ' + why : 'Couldn’t delete ' + title + '. Try again.', 'error', say);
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

  /* What a request that was taken is told: where somebody else's ask has the title on its way,
     the server's sentence and whether an email comes; else that it is queued. */
  function takenLine(reply, title, mail) {
    if (!(reply && reply.joined)) return title + ' is queued.';
    var said = /[.!?…]$/.test(reply.message) ? reply.message : reply.message + '.';
    return (said + ' ' + mailLine(mail)).trim();
  }

  /* The toast's options: where to change it when no email will come. */
  function queuedAgainOpts(mail) {
    var opts = { variant: 'success' };
    if (mail === 'none' || mail === 'off') {
      opts.action = { label: 'Your emails', onClick: function () { window.location.href = SETTINGS_URL; } };
    }
    return opts;
  }

  function toastQueuedAgain(name, mail) {
    var line = mailLine(mail);
    toast(name + ' is queued.' + (line ? ' ' + line : ''), queuedAgainOpts(mail));
  }

  /* A line from the card's button knows nothing of the person's email: ask, and promise
     nothing if the answer does not come. */
  function toastQueuedAgainAsking(name) {
    window.MM.api.get('/api/users/me/notifications').then(function (n) {
      toastQueuedAgain(name, n.mail);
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
  function isAdmin() { return !!pageData().is_admin; }

  function viewerRefusal(err) {
    if (err && err.data && err.data.setup) return err.data.setup;
    if (isAdmin() || !err || !(err.status >= 500)) return null;
    return err.data && err.data.retry === false ? 'It can’t be added right now.' : 'Try again later.';
  }

  /* What asks for the film, or for the seasons *numbers* of the show (null for all of it):
     {url, body} out of the title's answer *d* and its `now`, or null where nothing can be
     asked. A show nobody follows yet is asked for whole with no season lists, so that later
     seasons come too. */
  function askRequest(d, numbers) {
    var whole = d.download && d.download.request;
    if (d.kind === 'movie') return (d.now.evicted && d.now.evicted.request) || (d.now.plex && d.now.plex.request) || whole;
    if (!numbers) return whole || d.seasons_request;
    var req = d.seasons_request || whole;
    if (!req) return null;
    var lists = { search_seasons: numbers };
    if (!d.now.tracked) {
      lists.monitored_seasons = numbers.concat((d.seasons || []).filter(function (s) {
        return s.in_library && s.number && numbers.indexOf(s.number) < 0;
      }).map(function (s) { return s.number; }));
    }
    return { url: req.url, body: Object.assign({}, req.body, lists) };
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

  /* The rows, shown again, have the heights they had: hidden, the cards of Watch next that are far
     off forget theirs, and an estimate in their place would put the page back somewhere else.
     Drawn whole for two frames, they know them again. */
  function wholeRows(browse) {
    browse.classList.add('is-whole');
    requestAnimationFrame(function () {
      requestAnimationFrame(function () { browse.classList.remove('is-whole'); });
    });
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

  var LIBRARY_RE = /^(movie|show)-[0-9]+$/;

  function idOf(item, field, re) { return re.test(item[field] || '') ? item[field] : re.test(item.ref || '') ? item.ref : ''; }

  /* Whether *a* and *b* are one title by their ids: a TMDB ref on each side, else a library
     ref on each. Null where they share neither, which leaves it to their names. */
  function sameById(a, b) {
    var x = idOf(a, 'tmdb_ref', TMDB_RE), y = idOf(b, 'tmdb_ref', TMDB_RE);
    if (x && y) return x === y;
    x = idOf(a, 'library_ref', LIBRARY_RE);
    y = idOf(b, 'library_ref', LIBRARY_RE);
    return x && y ? x === y : null;
  }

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
      card.appendChild(tools);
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

  /* Beside the marks of a title page: an episode's row steps back once it is watched, saying so
     to a screen reader. */
  function rowWatched(row, watched) {
    var a = row.querySelector('.watch-ep');
    var title = a && a.querySelector('.watch-ep__title');
    if (!title) return;
    a.classList.toggle('watch-ep--watched', watched);
    var said = title.querySelector('.sr-only');
    if (watched && !said) title.appendChild(el('span', 'sr-only', ', watched'));
    else if (!watched && said) said.remove();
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

  function button(cls, text) {
    var b = el('button', cls, text);
    b.type = 'button';
    return b;
  }

  /* Where a picture is put where it goes, with nothing animated. */
  function plain() {
    return reduceMotion() || window.matchMedia('(forced-colors: active)').matches || window.innerWidth < 700 || window.innerHeight <= 500;
  }

  /* A click with nothing held, which the page may answer in place of the link. */
  function plainClick(e) {
    return !(e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);
  }

  /* ── A trailer, in YouTube's own player ── */

  var TRAILER_ORIGIN = 'https://www.youtube-nocookie.com';
  var YOUTUBE_KEY_RE = /^[A-Za-z0-9_-]{11}$/;

  function trailerKey(d) {
    return d && d.trailer_key && YOUTUBE_KEY_RE.test(d.trailer_key) ? d.trailer_key : null;
  }

  function tellTrailer(frame, message) {
    if (frame.contentWindow) frame.contentWindow.postMessage(JSON.stringify(message), TRAILER_ORIGIN);
  }

  window.MMWatch = window.MMWatch || {};
  window.MMWatch.core = {
    button: button,
    plain: plain,
    plainClick: plainClick,
    TRAILER_ORIGIN: TRAILER_ORIGIN,
    trailerKey: trailerKey,
    tellTrailer: tellTrailer,
    sheetPull: sheetPull,
    markOf: markOf,
    sameById: sameById,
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
    byId: byId,
    pageData: pageData,
    skelLine: skelLine,
    isAdmin: isAdmin,
    el: el,
    aiLabel: aiLabel,
    sparkle: sparkle,
    toArray: toArray,
    plural: plural,
    posterTitle: posterTitle,
    cardWords: cardWords,
    stateBadge: stateBadge,
    copy: copy,
    safePath: safePath,
    posterAt: posterAt,
    cardPoster: cardPoster,
    toast: toast,
    sayDeleted: sayDeleted,
    sayNotDeleted: sayNotDeleted,
    takenLine: takenLine,
    clearErrors: clearErrors,
    settingsUrl: SETTINGS_URL,
    toastQueuedAgainAsking: toastQueuedAgainAsking,
    viewerRefusal: viewerRefusal,
    askRequest: askRequest,
    reduceMotion: reduceMotion,
    coarsePointer: coarsePointer,
    token: token,
    tokenMs: tokenMs,
    fadeIn: fadeIn,
    cardExit: cardExit,
    clearArea: clearArea,
    wholeRows: wholeRows,
    focusSoftly: focusSoftly,
    drawTools: drawTools,
    spareFocus: spareFocus,
    swap: swap,
    flip: flip,
    atFoot: atFoot,
    atTop: atTop
  };
})();
