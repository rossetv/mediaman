/* Watch: the picks shown large over Recommended's grid, the spotlight first: each with its
 * picture, why it is a pick, its scores, and what can be done with it there and then (Get or Play,
 * its trailer, Seen it, the title's page and the ratings). With two or more it is a carousel: a
 * strip of them under the one shown, which turns on by itself until the person takes it over.
 * On MMWatch.spotlight:
 *
 *   node(items)  the hero of cards of /api/watch/recommended, the spotlight first, or null for none
 *   node(items, {act})  the hero of other titles, in their own order: any title ref will do, and
 *                act(item, title) may give the button that stands in Get's place
 *   stop(root)   the heroes in *root*, about to be taken off the page, stop listening
 *   parts        its buttons and links, for Recommended's row of top picks (watch/top-picks.js)
 *
 * Its titles and More info are links with the card's data-title-ref, so the detail opens them as
 * it opens a card; the eye is the title page's (watch/marks.js), the thumbs ratings.js's.
 * Needs watch/core.js, downloads/say.js and title/words.js; watch/detail.js and ratings.js where loaded.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var el = core.el;
  var icon = window.MM.dom.icon;
  var safePath = core.safePath;

  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$|^(rec|pick)-[0-9]{1,10}$/;
  var YOUTUBE_KEY_RE = /^[A-Za-z0-9_-]{11}$/;
  var TMDB_RE = /^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var PREVIEW_URL = '/api/watch/preview/';
  var MOST = 5;
  var SWIPE_PX = 48;
  var IMG_SIZE_RE = /^(\/api\/watch\/img\/tmdb\/)w[0-9]+\//;
  // The strip's pictures are drawn 72 px wide on a desktop, which w185 serves at twice the density;
  // on a phone and a tablet they follow the screen's width (the calc()s are fitted to the CSS's
  // grid and padding), and from about 700 px at twice the density it takes w342.
  var THUMB_SIZE = 'w185';
  var THUMB_SIZE_LARGE = 'w342';
  var THUMB_SIZES = '(max-width: 599.98px) calc(20vw - 23px), (max-width: 1199.98px) calc(18.5vw - 38px), 72px';
  var PHONE = '(max-width: 599.98px)';
  // How much of it must be in view for it to turn by itself.
  var IN_VIEW = 0.35;
  // A pick's own controls, matched across picks when a swipe moves the focus.
  var CONTROLS = ['rec-spot__link', 'rec-spot__get', 'rec-spot__trailer', 'rec-spot__seen', 'rec-spot__more'];

  var live = []; // what each hero on the page listens to, and how it stops
  var made = 0; // heroes made, so each one's ids are its own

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

  /* A proxied TMDB image's address at another of the proxy's sizes; any other address as it is. */
  function sized(src, size) {
    return src.replace(IMG_SIZE_RE, '$1' + size + '/');
  }

  /* The picture behind a pick, asked for once *load* is called. */
  function picture(item) {
    var art = el('div', 'rec-spot__art');
    art.setAttribute('data-tint', String(core.tint(item.title)));
    var wide = safePath(item.backdrop_url);
    var src = wide || safePath(item.poster_url);
    if (!src) {
      art.setAttribute('data-noart', '');
      return { node: art, img: null, load: function () {} };
    }
    var img = el('img', 'rec-spot__bg' + (wide ? '' : ' rec-spot__bg--fill'));
    img.setAttribute('alt', '');
    img.setAttribute('decoding', 'async');
    img.setAttribute('data-broken-on-error', '');
    art.appendChild(img);
    return { node: art, img: img, load: function () { if (!img.hasAttribute('src')) img.setAttribute('src', src); } };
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

  /* ── Get ──
     The one button of a title off its own page (here, in the row of top picks and in a card's
     preview): what js/title/words.js says of the title's preview *d* and its `now`. On
     MMWatch.asking, for watch/preview.js too. */

  var LOOKS = { play: 'watch-btn--play', get: 'btn--primary', off: 'btn--primary', way: 'watch-btn--grey', stuck: 'watch-btn--grey' };
  var DOWNLOADS = '/?dl=1';

  function isAdmin() {
    var node = document.getElementById('watch-page-data');
    try { return !!JSON.parse(node ? node.textContent : '{}').is_admin; } catch (e) { return false; }
  }

  function standOf(d) { return d.now ? window.MM.title.words.stand(d, d.now, isAdmin()) : null; }

  /* *b* made to look and to say what *stand* does, in *text*; *own* and *inner* are the classes
     of the place it stands in. */
  function dress(b, own, stand, text, inner) {
    var downloads = stand.mode === 'way' || stand.mode === 'stuck';
    b.className = 'btn ' + own + ' ttl-go is-' + stand.mode + ' ' + LOOKS[stand.mode];
    b.textContent = '';
    if (stand.pct > 0) {
      var fill = b.appendChild(el('span', 'ttl-go__fill'));
      fill.setAttribute('aria-hidden', 'true');
      fill.style.transform = 'scaleX(' + Math.min(stand.pct, 100) / 100 + ')';
    }
    var said = b.appendChild(el('span', 'ttl-go__face' + (inner ? ' ' + inner : '')));
    if (stand.icon) said.appendChild(icon(stand.icon));
    said.appendChild(el('span', 'ttl-go__text', text));
    if (downloads) b.setAttribute('data-dl-open', '');
    else b.removeAttribute('data-dl-open');
    if (downloads) b.setAttribute('aria-label', text + '. See it in Downloads');
    else b.removeAttribute('aria-label');
    if (stand.mode === 'off') b.setAttribute('aria-disabled', 'true');
    else b.removeAttribute('aria-disabled');
  }

  /* The line under it, or null; *get*(seasons) is the press some lines offer. */
  function lineOf(d, cls, get) {
    var line = d.now && window.MM.title.words.line(d, d.now, isAdmin());
    if (!line) return null;
    var words = el('span', null, line.text);
    var link = line.link;
    if (link) {
      var href = { downloads: DOWNLOADS, settings: '/settings#setg-downloading', mail: core.settingsUrl }[link.act];
      var a = el(href ? 'a' : 'button', 'ttl-link', link.text);
      if (href) a.setAttribute('href', href);
      else a.setAttribute('type', 'button');
      if (link.act === 'downloads') a.setAttribute('data-dl-open', '');
      if (link.act === 'get') a.addEventListener('click', function () { get(link.seasons); });
      if (line.text) words.appendChild(document.createTextNode(' '));
      words.appendChild(a);
    }
    var p = el('p', cls + (line.bad ? ' ttl-bad' : ''));
    if (line.bad) p.appendChild(icon('i-triangle-exclamation'));
    p.appendChild(words);
    return p;
  }

  /* What asks for the film, or for the seasons *numbers* of the show (null for all of it). A
     show nobody follows yet is asked for whole with no season lists, so that later seasons come
     too. */
  function requestOf(d, numbers) {
    var whole = d.download && d.download.request;
    if (d.kind === 'movie') return (d.now.evicted && d.now.evicted.request) || whole;
    if (!numbers || !whole) return whole;
    var lists = { search_seasons: numbers };
    if (!d.now.tracked) {
      lists.monitored_seasons = numbers.concat((d.seasons || []).filter(function (s) {
        return s.in_library && numbers.indexOf(s.number) < 0;
      }).map(function (s) { return s.number; }));
    }
    return { url: whole.url, body: Object.assign({}, whole.body, lists) };
  }

  /* Ask for it. Answers {asked, setup}: whether the title is now to be read again, and whether
     setup keeps it from being looked for; what there is to tell of it is told here. */
  function send(d, numbers) {
    var req = requestOf(d, numbers);
    var url = req && safePath(req.url);
    if (!url) {
      core.toast('It can’t be asked for just now.', { variant: 'error' });
      return Promise.resolve({ asked: false });
    }
    return MM.api.post(url, req.body).then(function (r) {
      if (r.setup) core.toast(r.setup, { variant: 'info', duration: 10000 });
      // Somebody else's asking has it on its way already.
      else if (r.joined) core.toast(r.message, { variant: 'success' });
      if ((r.seasons || []).some(function (s) { return s.result === 'failed' || s.result === 'unrecorded'; })) {
        core.toast(r.message || 'Couldn’t add all of those.', { variant: 'error' });
      }
      return { asked: true, setup: !!r.setup };
    }, function (err) {
      var said = err.data || {};
      if (said.duplicate) return { asked: true };
      var setup = said.setup;
      if (err.status === 409) {
        core.toast(setup ? d.title + ' was asked for already. ' + setup : MM.api.messageOf(err, d.title + ' has already been added.'),
          { variant: 'info', duration: setup ? 10000 : undefined });
        return { asked: true, setup: !!setup };
      }
      // A 4xx but 429 is final: no try again, and a viewer is not told which service refused.
      var final = err.status >= 400 && err.status < 500 && err.status !== 429;
      var why = core.viewerRefusal(err) ||
        (final && !isAdmin() ? 'It can’t be added right now.' : MM.api.messageOf(err, final ? '' : 'Try again.'));
      core.toast('Couldn’t add ' + d.title + '.' + (why ? ' ' + why : ''), { variant: 'error', duration: setup ? 10000 : 0 });
      return { asked: false };
    });
  }

  /* How it stands now, read once after a press. */
  function readNow(d) {
    return MM.api.get('/api/watch/title/' + encodeURIComponent(d.now.library_ref || d.ref) + '/now').then(function (now) {
      d.now = now;
    });
  }

  watch.asking = { stand: standOf, dress: dress, line: lineOf, send: send, read: readNow };

  /* Get waits for what the title's preview says of it. */
  function download(item, title) {
    var b = button('btn btn--lg btn--primary rec-spot__get');
    face(b, 'Get', 'i-download');
    // As wide as its widest words from the start, so nothing beside it moves when they change.
    b.setAttribute('data-widest', 'Get the whole show');
    b.setAttribute('aria-disabled', 'true');
    b.classList.add('is-waiting');
    var data = null;
    var line = null;
    var sending = false;
    var heard; // the state last told of it from elsewhere

    function settled(text, iconName) {
      face(b, text, iconName);
      b.className = 'btn btn--lg watch-btn--grey rec-spot__get';
      b.removeAttribute('data-dl-open');
      b.removeAttribute('aria-label');
      b.setAttribute('aria-disabled', 'true');
    }

    function show() {
      var stand = standOf(data);
      if (line) line.remove();
      line = null;
      if (!stand || stand.mode === 'none') {
        if (data.in_library) settled('Ready to watch', 'i-circle-check');
        else settled('Not available', 'i-circle-info');
        return;
      }
      dress(b, 'btn--lg rec-spot__get', stand, stand.mode === 'play' ? stand.text.split(' ')[0] : stand.text, 'rec-spot__face');
      // A line only under what a press does not get, and while setup keeps it from being looked for.
      if (stand.mode === 'play' || (stand.mode === 'get' && !data.now.setup) || !b.parentNode) return;
      line = lineOf(data, 'rec-spot__line', press);
      if (line) b.parentNode.after(line);
    }

    function draw(d) {
      data = d;
      b.classList.remove('is-waiting');
      show();
    }

    function press(seasons) {
      if (sending) return;
      sending = true;
      b.setAttribute('aria-busy', 'true');
      send(data, seasons).then(function (r) {
        if (!r.asked) return;
        if (!r.setup) {
          document.dispatchEvent(new CustomEvent('mm:title-changed', {
            detail: { ref: item.pick_ref, download_state: 'queued', download_pct: null, title: item.title, kind: item.kind, year: item.year }
          }));
        }
        return readNow(data).then(show, function () { b.setAttribute('aria-disabled', 'true'); });
      }).then(function () {
        sending = false;
        b.removeAttribute('aria-busy');
      });
    }

    b.addEventListener('click', function () {
      if (sending || b.getAttribute('aria-disabled') === 'true') return;
      // Nothing known of it: its page is where it is had.
      if (!data) { title.click(); return; }
      var stand = standOf(data);
      if (stand.mode === 'get') press(stand.seasons);
      else if (stand.mode === 'play') {
        var href = safePath(stand.href);
        if (href) window.location.assign(href);
      }
    });

    function read() {
      return MM.api.get(PREVIEW_URL + encodeURIComponent(item.pick_ref)).then(draw, function () {
        b.classList.remove('is-waiting');
        b.removeAttribute('aria-disabled');
      });
    }

    var asked = false;

    /* Fetched or let go elsewhere on the page (its title page, a card): the button follows. */
    function changed(e) {
      if (!b.isConnected) { off(); return; }
      var d = e.detail;
      if (!asked || !d || sending || (d.ref !== item.pick_ref && !sameTitle(d, item))) return;
      // The title's page tells of every step of a download: it is asked about again only as it turns.
      if (d.download_state === heard) return;
      heard = d.download_state;
      read();
    }
    function off() {
      document.removeEventListener('mm:title-changed', changed);
      live = live.filter(function (l) { return l.node !== b; });
    }
    document.addEventListener('mm:title-changed', changed);
    live.push({ node: b, off: off });

    // What the title's preview says is asked for once its pick is about to be shown.
    b.wake = function () {
      if (asked) return;
      asked = true;
      read();
    };
    return b;
  }

  /* Spotlights within *root*, as it is emptied, stop following the page. */
  function stop(root) {
    live.filter(function (l) { return root.contains(l.node); }).forEach(function (l) { l.off(); });
  }

  function sameTitle(d, item) {
    return !!d.title && d.title === item.title && d.kind === item.kind && (d.year || null) === (item.year || null);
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

  /* One pick's words and actions: *place* its number among *count*. */
  function slide(item, place, count, ids, act) {
    var inner = el('div', 'rec-spot__inner');
    var tall = safePath(item.poster_url);
    var poster = null;
    if (tall) {
      poster = el('img', 'rec-spot__poster');
      poster.setAttribute('alt', '');
      poster.setAttribute('decoding', 'async');
      poster.setAttribute('data-broken-on-error', '');
      inner.appendChild(poster);
    }

    // On a phone the poster stands beside the head alone, and the rest under both.
    var body = el('div', 'rec-spot__body');
    var head = body.appendChild(el('div', 'rec-spot__head'));
    var kicker = el('p', 'rec-spot__kicker');
    kicker.appendChild(core.aiLabel('Top pick'));
    if (count > 1) kicker.appendChild(el('span', 'rec-spot__count', (place + 1) + ' of ' + count));
    if (item.new) kicker.appendChild(el('span', 'rec-new', 'New'));
    head.appendChild(kicker);
    var heading = el('h2', 'rec-spot__title');
    heading.id = ids + 'title-' + place;
    var title = heading.appendChild(titleLink('rec-spot__link', item, item.title));
    head.appendChild(heading);
    head.appendChild(facts(item));
    if (item.reason) body.appendChild(el('p', 'rec-spot__reason', item.reason));

    var actions = el('div', 'rec-spot__actions');
    var get = (act && act(item, title)) || download(item, title);
    [get, trailer(item, title), seen(item), more(item)].forEach(function (n) {
      if (n) actions.appendChild(n);
    });
    body.appendChild(actions);
    var rate = rating(item);
    if (rate) body.appendChild(rate);
    inner.appendChild(body);
    // Its poster is asked for once it is about to be shown.
    function dress() {
      if (poster && !poster.hasAttribute('src')) poster.setAttribute('src', tall);
    }
    return { node: inner, heading: heading, wake: get.wake || function () {}, dress: dress };
  }

  /* A pick in the strip: its picture, small, or on a phone its poster, which carries its name
     where there is no room for the words; its name, and a line that fills while it stands. Its
     pictures are asked for as it is made, not after the big picture, which they are far smaller than. */
  function tab(item, ids, place) {
    var t = el('button', 'rec-spot__tab');
    t.type = 'button';
    t.id = ids + 'tab-' + place;
    t.setAttribute('role', 'tab');
    t.setAttribute('aria-controls', ids + 'slide-' + place);
    var thumb = t.appendChild(el('span', 'rec-spot__thumb'));
    var wide = safePath(item.backdrop_url);
    var tall = safePath(item.poster_url);
    if (wide || tall) {
      var frame = thumb.appendChild(el('picture'));
      var phone = null;
      if (wide && tall) {
        phone = frame.appendChild(el('source'));
        phone.setAttribute('media', PHONE);
      }
      var img = frame.appendChild(el('img'));
      img.setAttribute('alt', '');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      var set = function (src) {
        return sized(src, THUMB_SIZE) + ' 185w, ' + sized(src, THUMB_SIZE_LARGE) + ' 342w';
      };
      // The poster the pick's slide shows, so a phone draws it from what it already has.
      if (phone) phone.setAttribute('srcset', tall);
      var main = wide || tall;
      img.setAttribute('srcset', set(main));
      img.setAttribute('sizes', THUMB_SIZES);
      img.setAttribute('src', sized(main, THUMB_SIZE));
    }
    var words = t.appendChild(el('span', 'rec-spot__words'));
    words.appendChild(el('span', 'rec-spot__name', item.title));
    var kind = item.kind === 'movie' ? 'Movie' : 'TV';
    words.appendChild(el('span', 'rec-spot__sub', typeof item.year === 'number' ? kind + ' · ' + item.year : kind));
    var track = t.appendChild(el('span', 'rec-spot__track'));
    track.setAttribute('aria-hidden', 'true');
    var fill = track.appendChild(el('i', 'rec-spot__fill'));
    return { node: t, fill: fill };
  }

  /* The control in pick *to* that does what *control* does in another, or null for none. */
  function counterpart(control, to) {
    var mark = CONTROLS.filter(function (c) { return control.classList.contains(c); })[0];
    if (mark) return to.querySelector('.' + mark);
    var rate = control.closest('.rec-spot__rate');
    var other = to.querySelector('.rec-spot__rate');
    if (!rate || !other) return null;
    return other.querySelectorAll('button')[Array.prototype.indexOf.call(rate.querySelectorAll('button'), control)] || null;
  }

  /* Whether a menu, a dialog or a title's page is open over the page. */
  function covered() {
    return document.documentElement.classList.contains('has-ttl') ||
      !!document.querySelector('[aria-expanded="true"], [role="dialog"][aria-hidden="false"], dialog[open]');
  }

  function node(items, how) {
    var refs = how ? REF_RE : PICK_RE;
    var list = (items || []).filter(function (item) {
      return item && refs.test(item.pick_ref || '') && item.title;
    }).slice(0, MOST);
    if (!list.length) return null;
    // A new order on each load, so the same pick does not always lead. Others come best first.
    for (var k = how ? 0 : list.length - 1; k > 0; k--) {
      var j = Math.floor(Math.random() * (k + 1));
      var swap = list[k];
      list[k] = list[j];
      list[j] = swap;
    }
    var ids = 'rec-spot-' + (++made) + '-';
    var many = list.length > 1;
    var box = el('section', 'rec-spot' + (many ? ' rec-spot--deck' : ''));
    var arts = box.appendChild(el('div', 'rec-spot__arts'));
    arts.setAttribute('aria-hidden', 'true');
    var slides = box.appendChild(el('div', 'rec-spot__slides'));
    var parts = list.map(function (item, i) {
      var art = picture(item);
      arts.appendChild(art.node);
      var s = slide(item, i, list.length, ids, how && how.act);
      s.node.id = ids + 'slide-' + i;
      slides.appendChild(s.node);
      return { item: item, art: art, slide: s };
    });
    // The first picture is asked for alone, so nothing keeps it waiting; any other wanted
    // meanwhile is asked for once it is in.
    var waiting = [];
    function later(load) {
      if (waiting) waiting.push(load);
      else load();
    }
    function rest() {
      var wanted = waiting || [];
      waiting = null;
      wanted.forEach(function (load) { load(); });
    }
    var first = parts[0].art.img;
    parts[0].art.load();
    if (!first || first.complete) rest();
    else {
      first.addEventListener('load', rest);
      first.addEventListener('error', rest);
    }
    parts[0].art.node.classList.add('is-on');
    parts[0].slide.dress();
    parts[0].slide.wake();
    if (!many) {
      box.setAttribute('aria-labelledby', parts[0].slide.heading.id);
      return box;
    }
    return deck(box, slides, parts, ids, later);
  }

  /* The carousel of *parts*: one shown, the strip of all under it and Pause. It turns every few
     seconds, round and round, unless motion is to be reduced; it waits while the person is on it,
     reads or works elsewhere over it, or the page is not seen, and a pick chosen turns on from
     there. Only Pause stops it, until Play. */
  function deck(box, slides, parts, ids, later) {
    var count = parts.length;
    var reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
    box.setAttribute('aria-roledescription', 'carousel');
    box.setAttribute('aria-label', 'Top picks for you');
    var bar = box.appendChild(el('div', 'rec-spot__strip'));
    var tabs = bar.appendChild(el('div', 'rec-spot__tabs'));
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'Top picks');
    var pause = bar.appendChild(el('button', 'btn btn--icon watch-btn--grey rec-spot__pause'));
    pause.type = 'button';

    var at = 0; // the pick shown
    var art = 0; // the picture shown, which follows once its own has come
    var running = !reduce.matches;
    var held = { over: false, focus: false, away: false, hidden: !!document.hidden, covered: false, touch: false };
    var drawn = null; // whether Pause shows Pause or Play
    var over = window.MutationObserver ? new window.MutationObserver(function () { hold('covered', covered()); }) : null;
    var watching = false;

    parts.forEach(function (p, i) {
      var s = p.slide.node;
      s.setAttribute('role', 'tabpanel');
      s.setAttribute('aria-roledescription', 'slide');
      s.setAttribute('aria-label', (i + 1) + ' of ' + count);
      s.classList.add('rec-spot__slide');
      p.tab = tab(p.item, ids, i);
      tabs.appendChild(p.tab.node);
      p.tab.fill.addEventListener('animationiteration', function () { if (i === at && running) step(); });
      p.tab.node.addEventListener('click', function () { choose(i, false); });
    });

    function showArt(i) {
      var img = parts[i].art.img;
      // One not yet asked for counts as complete, and would show nothing.
      if (img && (!img.complete || !img.hasAttribute('src'))) {
        img.addEventListener('load', function () { if (at === i) showArt(i); });
        return;
      }
      art = i;
      parts.forEach(function (p, n) { p.art.node.classList.toggle('is-on', n === art); });
    }

    /* A pick about to be shown: its preview, picture and poster are asked for. */
    function wake(i) {
      parts[i].slide.wake();
      later(parts[i].art.load);
      later(parts[i].slide.dress);
    }

    /* Menus over the page matter only while it turns by itself. */
    function follow() {
      if (!over || watching === running) return;
      watching = running;
      if (!running) {
        over.disconnect();
        return;
      }
      held.covered = covered();
      over.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
      over.observe(document.body, { subtree: true, attributes: true, attributeFilter: ['aria-expanded', 'aria-hidden', 'open'] });
    }

    function paint() {
      follow();
      parts.forEach(function (p, i) {
        var on = i === at;
        p.slide.node.classList.toggle('is-on', on);
        p.slide.node.inert = !on;
        p.tab.node.classList.toggle('is-on', on);
        p.tab.node.setAttribute('aria-selected', String(on));
        p.tab.node.tabIndex = on ? 0 : -1;
      });
      wake(at);
      wake((at + 1) % count);
      if (art !== at) showArt(at);
      var still = held.over || held.focus || held.away || held.hidden || held.covered || held.touch;
      box.classList.toggle('is-running', running);
      box.classList.toggle('is-held', running && still);
      // Only a turn the person makes is read out: one while it turns by itself is not.
      slides.setAttribute('aria-live', running && !still ? 'off' : 'polite');
      pause.hidden = reduce.matches;
      // Drawn anew only as it turns on or off: a press holds it, and a node swapped under the
      // pointer as it is pressed loses the click.
      if (drawn === running) return;
      drawn = running;
      pause.textContent = '';
      pause.appendChild(icon(running ? 'i-pause' : 'i-play'));
      pause.setAttribute('aria-label', running ? 'Pause the top picks' : 'Play the top picks');
      pause.setAttribute('title', running ? 'Pause' : 'Play');
    }

    function step() {
      at = (at + 1) % count;
      paint();
    }

    function choose(i, focus) {
      at = (i + count) % count;
      paint();
      if (focus) parts[at].tab.node.focus();
    }

    tabs.addEventListener('keydown', function (e) {
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      var to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: count - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      choose(to, true);
    });
    pause.addEventListener('click', function () {
      running = !running;
      held.touch = false;
      paint();
    });

    function hold(what, on) {
      if (held[what] === on) return;
      held[what] = on;
      paint();
    }
    // A touch has no leaving: a mouse resting on it holds it, and a touch holds it until it leaves view or the page is hidden.
    box.addEventListener('pointerdown', function (e) {
      if ((e.pointerType === 'touch' || e.pointerType === 'pen') && !pause.contains(e.target)) hold('touch', true);
    });
    box.addEventListener('pointerenter', function (e) { if (e.pointerType === 'mouse') hold('over', true); });
    box.addEventListener('pointerleave', function (e) { if (e.pointerType === 'mouse') hold('over', false); });
    // The focus of keys holds it, and so does any focus in the pick shown, which would be lost as it turned.
    // The one a click leaves on the tabs would keep it still once the mouse has gone.
    box.addEventListener('focusin', function (e) {
      hold('focus', e.target.matches(':focus-visible') || parts[at].slide.node.contains(e.target));
    });
    box.addEventListener('focusout', function (e) { if (!box.contains(e.relatedTarget)) hold('focus', false); });
    function seen() {
      if (document.hidden) held.touch = false;
      hold('hidden', !!document.hidden);
    }
    function motion() {
      if (reduce.matches) running = false;
      paint();
    }
    document.addEventListener('visibilitychange', seen);
    if (reduce.addEventListener) reduce.addEventListener('change', motion);
    var sight = null;
    if (window.IntersectionObserver) {
      sight = new window.IntersectionObserver(function (es) {
        var away = es[es.length - 1].intersectionRatio < IN_VIEW;
        if (away) held.touch = false;
        hold('away', away);
      }, { threshold: IN_VIEW });
      sight.observe(box);
    }
    live.push({ node: box, off: function () {
      document.removeEventListener('visibilitychange', seen);
      if (reduce.removeEventListener) reduce.removeEventListener('change', motion);
      if (sight) sight.disconnect();
      if (over) over.disconnect();
      live = live.filter(function (l) { return l.node !== box; });
    } });

    /* A swipe across the picks, on a touch screen, goes to the next or the one before. */
    var x0 = null;
    var y0 = null;
    box.addEventListener('touchstart', function (e) {
      if (e.touches.length !== 1 || e.target.closest('.rec-spot__strip, .rate')) { x0 = null; return; }
      x0 = e.touches[0].clientX;
      y0 = e.touches[0].clientY;
    }, { passive: true });
    box.addEventListener('touchend', function (e) {
      if (x0 === null) return;
      var dx = e.changedTouches[0].clientX - x0;
      var dy = e.changedTouches[0].clientY - y0;
      x0 = null;
      if (Math.abs(dx) < SWIPE_PX || Math.abs(dx) < Math.abs(dy) * 1.5) return;
      var had = document.activeElement;
      var from = parts[at].slide.node;
      choose(at + (dx < 0 ? 1 : -1), false);
      // The pick it was on is shut to the focus now: it goes to the same control of this one.
      if (had && from.contains(had)) {
        (counterpart(had, parts[at].slide.node) || parts[at].tab.node).focus({ preventScroll: true });
      }
    });

    paint();
    return box;
  }

  watch.spotlight = { node: node, stop: stop,
    parts: { download: download, more: more, seen: seen, titleLink: titleLink, sized: sized } };
})();
