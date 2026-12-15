/* Watch: the pick shown large over Recommended's grid, another each visit: its picture, why it
 * is a pick, its scores, and what can be done with it there and then (Download, its trailer,
 * Seen it, the title's page and the ratings). On MMWatch.spotlight:
 *
 *   node(item)   the spotlight of a card of /api/watch/recommended, or null for none
 *   stop(root)   the spotlights in *root*, about to be taken off the page, stop listening
 *
 * Its title and More info are links with the card's data-title-ref, so the detail opens them as
 * it opens a card; the eye is the title page's (watch/marks.js), the thumbs ratings.js's.
 * Needs watch/core.js; watch/detail.js and ratings.js where loaded.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var el = core.el;
  var icon = window.MM.dom.icon;
  var safePath = core.safePath;

  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var YOUTUBE_KEY_RE = /^[A-Za-z0-9_-]{11}$/;
  var TMDB_RE = /^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var PREVIEW_URL = '/api/watch/preview/';

  var live = []; // each spotlight's Download on the page, and how it stops listening

  function button(cls, text, iconName) {
    var b = el('button', cls);
    b.type = 'button';
    if (iconName) b.appendChild(icon(iconName));
    if (text) b.appendChild(el('span', null, text));
    return b;
  }

  function face(b, text, iconName) {
    b.textContent = '';
    var drawn = b.appendChild(el('span', 'rec-spot__face'));
    drawn.appendChild(icon(iconName));
    drawn.appendChild(el('span', null, text));
  }

  /* A link that opens the title's page as its card does. */
  function titleLink(cls, item, text) {
    var a = el('a', cls, text);
    a.setAttribute('href', safePath(item.href) || '/#title=' + item.pick_ref);
    a.setAttribute('data-title-ref', item.pick_ref);
    a.setAttribute('data-pick-ref', item.pick_ref);
    a.setAttribute('data-kind', item.kind);
    if (item.reason) a.setAttribute('data-ai-why', item.reason);
    a.setAttribute('data-title', item.title);
    return a;
  }

  function picture(item) {
    var art = el('div', 'rec-spot__art');
    art.setAttribute('aria-hidden', 'true');
    art.setAttribute('data-tint', String(core.tint(item.title)));
    var wide = safePath(item.backdrop_url);
    var tall = safePath(item.poster_url);
    var src = wide || tall;
    if (src) {
      var img = el('img', 'rec-spot__bg' + (wide ? '' : ' rec-spot__bg--fill'));
      img.setAttribute('src', src);
      img.setAttribute('alt', '');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      art.appendChild(img);
    } else art.setAttribute('data-noart', '');
    return art;
  }

  /* "Movie · 2019" and the critics' scores. */
  function facts(item) {
    var line = el('p', 'rec-spot__facts');
    var kind = item.kind === 'movie' ? 'Movie' : 'TV';
    line.appendChild(el('span', null, typeof item.year === 'number' ? kind + ' · ' + item.year : kind));
    var scores = core.scores(item);
    if (scores) {
      scores.className = 'rec-spot__scores';
      line.appendChild(scores);
    }
    return line;
  }

  /* ── Download ── */

  /* Download waits for what the title's preview says of it: queued already, a show whose
     seasons are chosen on its page, or what to ask for. */
  function download(item, title) {
    var b = button('btn btn--lg btn--primary rec-spot__get');
    face(b, 'Download', 'i-download');
    // As wide as its widest words from the start, so nothing beside it moves when they change.
    b.setAttribute('data-widest', 'Ready to watch');
    b.setAttribute('aria-disabled', 'true');
    b.classList.add('is-waiting');
    var data = null;
    var sending = false;

    function settled(text, iconName) {
      face(b, text, iconName);
      b.className = 'btn btn--lg watch-btn--grey rec-spot__get';
      b.setAttribute('aria-disabled', 'true');
    }

    function draw(d) {
      data = d;
      b.classList.remove('is-waiting');
      var dl = d && d.download;
      if (!dl || d.in_library) { settled('Ready to watch', 'i-circle-check'); return; }
      if (dl.state === 'queued' || dl.state === 'downloading') { settled(dl.state === 'queued' ? 'Queued' : 'Downloading', 'i-clock'); return; }
      if (d.sonarr_tracked) { settled('Already added', 'i-circle-check'); return; }
      if (!dl.request) { settled('Not available', 'i-circle-info'); return; }
      if (many(d)) face(b, 'Pick seasons', 'i-download');
      b.removeAttribute('aria-disabled');
    }

    b.addEventListener('click', function () {
      if (sending || b.getAttribute('aria-disabled') === 'true') return;
      // Unknown here, or a show whose seasons are chosen: its page is where it is had.
      if (!data || many(data)) { title.click(); return; }
      var req = data.download.request;
      var url = safePath(req.url);
      if (!url) return;
      sending = true;
      b.setAttribute('aria-busy', 'true');
      MM.api.post(url, seasonsOf(data, req.body)).then(function () {
        core.toast(item.title + ' is queued.', { variant: 'success' });
        settled('Queued', 'i-clock');
        document.dispatchEvent(new CustomEvent('mm:title-changed', {
          detail: { ref: item.pick_ref, download_state: 'queued', download_pct: null, title: item.title, kind: item.kind, year: item.year }
        }));
      }, function (err) {
        if (err && err.status === 409) {
          settled('Queued', 'i-clock');
          core.toast(MM.api.messageOf(err, item.title + ' has already been added.'), { variant: 'info' });
          return;
        }
        var why = core.viewerRefusal(err) || MM.api.messageOf(err, 'Try again.');
        core.toast('Couldn’t add ' + item.title + '.' + (why ? ' ' + why : ''), { variant: 'error' });
      }).then(function () {
        sending = false;
        b.removeAttribute('aria-busy');
      });
    });

    function read() {
      return MM.api.get(PREVIEW_URL + encodeURIComponent(item.pick_ref)).then(draw, function () {
        b.classList.remove('is-waiting');
        b.removeAttribute('aria-disabled');
      });
    }

    /* Fetched or let go elsewhere on the page (its title page, a card): the button follows. */
    function changed(e) {
      if (!b.isConnected) { off(); return; }
      var d = e.detail;
      if (!d || sending || (d.ref !== item.pick_ref && !sameTitle(d, item))) return;
      var state = d.download_state;
      if (state === 'queued' || state === 'needs_attention') settled('Queued', 'i-clock');
      else if (state === 'downloading') settled('Downloading', 'i-clock');
      else if (state === 'in_library' || state === 'partial') settled('Ready to watch', 'i-circle-check');
      else read();
    }
    function off() {
      document.removeEventListener('mm:title-changed', changed);
      live = live.filter(function (l) { return l.node !== b; });
    }
    document.addEventListener('mm:title-changed', changed);
    live.push({ node: b, off: off });

    read();
    return b;
  }

  /* Spotlights within *root*, as it is emptied, stop following the page. */
  function stop(root) {
    live.filter(function (l) { return root.contains(l.node); }).forEach(function (l) { l.off(); });
  }

  function sameTitle(d, item) {
    return !!d.title && d.title === item.title && d.kind === item.kind && (d.year || null) === (item.year || null);
  }

  /* The seasons of a show still to be had, or null for a film or a show with no choice. */
  function wanted(d) {
    if (d.kind === 'movie' || !d.seasons || !d.seasons.length || !d.download.request || !d.download.request.body) return null;
    return d.seasons.filter(function (s) { return !s.in_library; });
  }

  function many(d) {
    var seasons = wanted(d);
    return !!seasons && seasons.length > 1;
  }

  function seasonsOf(d, body) {
    var payload = body ? Object.assign({}, body) : undefined;
    var seasons = wanted(d);
    if (seasons) {
      var numbers = seasons.map(function (s) { return s.number; });
      payload.monitored_seasons = numbers.concat(d.seasons.filter(function (s) { return s.in_library; }).map(function (s) { return s.number; }));
      payload.search_seasons = numbers;
    }
    return payload;
  }

  /* ── The rest ── */

  function trailer(item, title) {
    if (!YOUTUBE_KEY_RE.test(item.trailer_key || '') || !watch.detail) return null;
    var b = button('btn btn--lg watch-btn--grey rec-spot__trailer', 'Trailer', 'i-film');
    b.addEventListener('click', function () {
      watch.detail.open(item.pick_ref, { origin: title, title: item.title, kind: item.kind,
        pick: item.pick_ref, why: item.reason, trailer: item.trailer_key });
    });
    return b;
  }

  function seen(item) {
    var mark = core.markOf(item);
    if (!mark) return null;
    var b = core.markButton(mark, !!item.watched, item.title, item.kind === 'movie' ? 'Mark as watched' : 'Mark show as watched');
    b.classList.add('rec-spot__seen');
    b.setAttribute('data-mark-ref', item.pick_ref);
    return b;
  }

  function more(item) {
    var a = titleLink('btn btn--lg watch-btn--grey rec-spot__more', item, '');
    a.appendChild(icon('i-circle-info'));
    a.appendChild(el('span', null, 'More info'));
    a.setAttribute('aria-label', 'More info about ' + item.title);
    return a;
  }

  function rating(item) {
    var ratings = window.MM.ratings;
    var ref = TMDB_RE.test(item.tmdb_ref || '') ? item.tmdb_ref : '';
    if (!ratings || !ref) return null;
    ratings.know(ref, typeof item.level === 'number' ? item.level : null, [item.pick_ref]);
    var set = ratings.mount(ref);
    set.node.classList.add('rec-spot__rate');
    return set.node;
  }

  function node(item) {
    if (!item || !PICK_RE.test(item.pick_ref || '') || !item.title) return null;
    var box = el('section', 'rec-spot');
    box.setAttribute('aria-labelledby', 'rec-spot-title');
    box.appendChild(picture(item));

    var inner = el('div', 'rec-spot__inner');
    var tall = safePath(item.poster_url);
    if (tall) {
      var poster = el('img', 'rec-spot__poster');
      poster.setAttribute('src', tall);
      poster.setAttribute('alt', '');
      poster.setAttribute('decoding', 'async');
      poster.setAttribute('data-broken-on-error', '');
      inner.appendChild(poster);
    }

    // On a phone the poster stands beside the head alone, and the rest under both.
    var body = el('div', 'rec-spot__body');
    var head = body.appendChild(el('div', 'rec-spot__head'));
    var kicker = el('p', 'rec-spot__kicker');
    kicker.appendChild(core.aiLabel('Spotlight'));
    if (item.new) kicker.appendChild(el('span', 'rec-new', 'New'));
    head.appendChild(kicker);
    var heading = el('h2', 'rec-spot__title');
    heading.id = 'rec-spot-title';
    var title = heading.appendChild(titleLink('rec-spot__link', item, item.title));
    head.appendChild(heading);
    head.appendChild(facts(item));
    if (item.reason) body.appendChild(el('p', 'rec-spot__reason', item.reason));

    var actions = el('div', 'rec-spot__actions');
    [download(item, title), trailer(item, title), seen(item), more(item)].forEach(function (n) {
      if (n) actions.appendChild(n);
    });
    body.appendChild(actions);
    var rate = rating(item);
    if (rate) body.appendChild(rate);
    inner.appendChild(body);
    box.appendChild(inner);
    return box;
  }

  watch.spotlight = { node: node, stop: stop };
})();
