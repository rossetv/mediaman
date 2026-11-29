/* Watch page: the row of what this person asked for that is downloading, after Continue
 * watching; everybody's is in Downloading, which its heading opens. A card
 * fills with colour as its title comes in; one that is done says so for a
 * minute, then its poster goes to the front of Recently added. With nothing
 * downloading it stays, where downloads are set up, as one slim card that
 * opens Downloading. Its heading opens it too (watch/dlgrid.js).
 * Needs downloading.js, watch/core.js and watch/rows-load.js.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;
  var el = core.el;
  var icon = window.MM.dom.icon;
  var toArray = core.toArray;

  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var HREF = '/?dl=1';
  var STATES = {
    queued: ['is-queued'],
    searching: ['is-looking'],
    stuck: ['is-looking', 'is-stuck'],
    needs_attention: ['is-looking', 'is-stuck'],
    finding_copy: ['is-looking'],
    ready: ['is-ready']
  };
  var FLY_MS = 520;
  var AT_START_PX = 2;
  var REST_MS = 600; // a swipe goes on after the finger has gone
  var SCROLLED_MS = 200;
  var SAID_MS = 5000; // then it is taken back, so that the same words are read again
  var SWEEP_MS = 1700; // past the ring the new card arrives with
  var FLY_EASE = 'cubic-bezier(.3,.7,.2,1)';

  /* Done, and in the library to be played; one only added is not there yet. */
  function playable(item) { return item.state === 'ready' && item.playable !== false; }

  var slot = core.byId('watch-downloading');
  if (!slot || !window.MM.downloading) return;

  var inner = null;
  var scroller = null;
  var words = null; // { name, count, link, note }
  var cards = {}; // by key: { node, item, timer }
  // A finished download is told of for a day, but on this row its card stays for a minute.
  var CARD_S = 60;
  var landed = {}; // keys of what went to Recently added, until it downloads again
  var last = null; // the answer on show
  var starting = true;
  var saying = null;
  var closing = null;
  var opening = null;
  var noting = null;
  var staying = new WeakSet(); // the rows that do not snap while at their start
  var calm = null; // the slim card while nothing downloads
  var soon = 0; // how many titles are coming soon, as the downloads last said
  var setUp = (function () {
    try {
      var can = JSON.parse(core.byId('watch-page-data').textContent).can_download || {};
      return !!(can.movie || can.show);
    } catch (e) { return false; }
  })();

  // Outside the row, which is not there to be read out when it has nothing.
  var said = el('p', 'sr-only');
  said.setAttribute('role', 'status');
  slot.parentNode.insertBefore(said, slot);

  /* ── What a card says ── */

  /* As the server words it, and every card: "under a minute left", "20 min left", "1 h 5 min left". */
  function left(minutes) {
    if (minutes < 1) return 'under a minute left';
    if (minutes < 60) return minutes + ' min left';
    return Math.floor(minutes / 60) + ' h' + (minutes % 60 ? ' ' + minutes % 60 + ' min' : '') + ' left';
  }

  /* [what stands out, the rest] */
  function says(item) {
    if (item.state === 'ready') return ['', item.line || 'Ready to watch'];
    if (item.state === 'almost_ready') return item.line ? ['', item.line] : ['Almost ready', ''];
    /* What Radarr or Sonarr says is wrong is told to an admin alone. */
    // One mediaman stopped replacing says so alone: the reason is in the grid's menu.
    if (item.state === 'needs_attention' && !item.fixing && item.line) return [item.line, ''];
    if (item.state === 'needs_attention') return [item.fixing || item.line || 'Needs attention', item.attention ? ' · ' + item.attention : ''];
    if (item.state === 'finding_copy') return ['', 'Finding another copy'];
    // One paused in NZBGet says so on its line.
    if (item.state === 'queued') return ['', item.line || 'Queued'];
    if (item.state === 'stuck') return ['', 'Nothing found yet' + (item.line ? ' · ' + item.line : '')];
    if (item.state === 'searching') return ['', 'Looking for a copy'];
    return [item.percent + '%', typeof item.minutes_left === 'number' ? ' · ' + left(item.minutes_left) : ''];
  }

  /* says(), with the seasons of a show it is of until it is done. */
  function saysAll(item) {
    var text = says(item);
    var seasons = item.kind === 'show' && item.state !== 'ready' && Array.isArray(item.seasons) ? core.seasonsText(item.seasons) : '';
    if (seasons) text[1] += (text[0] || text[1] ? ' · ' : '') + seasons;
    return text;
  }

  /* What comes of a download that needs attention: that mediaman mends it, said on its line, else
     where an admin fixes it; a viewer is told only that it waits for one. */
  function hintOf(item) {
    if (item.state !== 'needs_attention' || item.fixing) return '';
    return item.retrying ? 'mediaman will look for another copy' : item.attention_hint || 'Won’t finish until an admin sorts it out';
  }

  function refOf(item) { return REF_RE.test(item.ref || '') ? item.ref : ''; }

  function hrefOf(item) { return (refOf(item) && core.safePath(item.href)) || HREF; }

  function image(className) {
    var img = el('img', className);
    img.setAttribute('alt', '');
    img.setAttribute('data-broken-on-error', '');
    return img;
  }

  /* The poster stands in where there is no wide picture. */
  function setPicture(img, item) {
    var poster = core.safePath(item.poster_url);
    var art = img.classList.contains('dw__pic') ? '' : core.safePath(item.art_url);
    var want = art || poster;
    if (want === img.getAttribute('data-of')) return;
    img.setAttribute('data-of', want);
    img.removeAttribute('data-broken');
    img.removeAttribute('data-next-src');
    if (art && poster) img.setAttribute('data-next-src', poster);
    if (want) img.setAttribute('src', want);
    else img.removeAttribute('src');
  }

  /* ── Cards ── */

  function build(item) {
    var card = el('article', 'watch-card dw');
    var link = el('a', 'dw__link');
    ['dw__art', 'dw__fill'].forEach(function (name) { link.appendChild(image(name)); });
    link.appendChild(el('span', 'dw__poster')).appendChild(image('dw__pic'));
    var text = el('span', 'dw__text');
    text.appendChild(el('span', 'dw__title', item.title));
    var line = text.appendChild(el('span', 'dw__line'));
    line.appendChild(el('strong'));
    line.appendChild(el('span'));
    text.appendChild(el('span', 'dw__fix')).hidden = true;
    link.appendChild(text);
    var go = el('span', 'dw__go');
    go.setAttribute('aria-hidden', 'true');
    go.appendChild(icon('i-play'));
    link.appendChild(go);
    ['dw__bar', 'dw__sweep'].forEach(function (name) {
      var part = el('span', name);
      part.setAttribute('aria-hidden', 'true');
      if (name === 'dw__bar') part.appendChild(el('i'));
      link.appendChild(part);
    });
    card.appendChild(link);
    return card;
  }

  function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

  /* What critics scored the title, over its name; redrawn only when that changes, as a poll repaints. */
  function setScores(node, item) {
    var title = node.querySelector('.dw__title');
    var had = title.parentNode.querySelector('.watch-card__scores');
    var scores = core.scores(item);
    if ((had ? had.textContent : '') === (scores ? scores.textContent : '')) return;
    if (had) had.parentNode.removeChild(had);
    if (scores) title.parentNode.insertBefore(scores, title);
  }

  /* What *node* shows of *item*; the grid draws the tops of its cards with it too. */
  function paint(node, item, lost) {
    var link = node.querySelector('.dw__link');
    toArray(link.querySelectorAll('img')).forEach(function (img) { setPicture(img, item); });
    var on = item.state === 'ready' && !playable(item) ? [] : STATES[item.state] || [];
    ['is-queued', 'is-looking', 'is-stuck', 'is-ready'].forEach(function (name) {
      node.classList.toggle(name, on.indexOf(name) >= 0);
    });
    node.classList.toggle('is-held', !!(item.held || lost));
    node.style.setProperty('--p', String(item.percent));
    var ref = refOf(item);
    link.setAttribute('href', hrefOf(item));
    link.toggleAttribute('data-dl-open', !ref);
    if (ref) {
      link.setAttribute('data-title-ref', ref);
      link.setAttribute('data-title', item.title);
      link.setAttribute('data-kind', item.kind === 'movie' ? 'movie' : 'show');
    } else ['data-title-ref', 'data-title', 'data-kind'].forEach(function (name) { link.removeAttribute(name); });
    setScores(node, item);
    var line = node.querySelector('.dw__line');
    var text = saysAll(item);
    setText(line.children[0], text[0]);
    setText(line.children[1], text[1]);
    var hint = hintOf(item);
    var fix = item.state === 'needs_attention' ? [item.attention, hint].filter(Boolean).join(' · ') : '';
    if (fix) line.setAttribute('title', fix);
    else line.removeAttribute('title');
    var where = node.querySelector('.dw__fix');
    setText(where, hint);
    where.hidden = !hint;
  }

  function patch(card, item, lost) {
    var wasReady = card.item && card.item.state === 'ready';
    card.item = item;
    paint(card.node, item, lost);
    if (item.state === 'ready' && !wasReady) {
      card.timer = setTimeout(function () { land(item.key, Object.keys(cards).length === 1); draw(last); }, Math.max(1, Math.min(item.ready_seconds || 1, CARD_S)) * 1000);
    }
    if (item.state !== 'ready') clearTimeout(card.timer);
  }

  /* ── The row ── */

  function buildRow() {
    inner = el('div', 'dlx__in');
    var section = el('section', 'watch-row');
    var head = section.appendChild(el('div', 'watch-row__head'));
    var link = head.appendChild(el('h2', 'watch-row__title')).appendChild(el('a', 'row-open'));
    link.setAttribute('href', HREF);
    link.setAttribute('data-dl-open', '');
    var name = link.appendChild(el('span', 'dlx__name'));
    var count = link.appendChild(el('span', 'dlx__count'));
    var cue = link.appendChild(el('span', 'row-open__cue'));
    var tail = cue.appendChild(el('span', 'row-open__words'));
    tail.appendChild(el('span', 'row-open__word', 'See all'));
    var end = tail.appendChild(el('span', 'row-open__end'));
    end.appendChild(el('span', 'row-open__total'));
    end.appendChild(icon('i-chevron-right'));
    head.appendChild(el('span', 'dlx__mine', 'Only your requests'));
    var notes = section.appendChild(el('div', 'dlx__notes'));
    var note = notes.appendChild(el('div')).appendChild(el('p', 'dlx__note'));
    note.hidden = true;
    note.appendChild(icon('i-triangle-exclamation'));
    var noteText = note.appendChild(el('span'));
    var viewport = section.appendChild(el('div', 'watch-row__viewport'));
    scroller = viewport.appendChild(el('div', 'watch-row__scroll'));
    scroller.setAttribute('tabindex', '0');
    scroller.setAttribute('role', 'region');
    inner.appendChild(section);
    slot.textContent = ''; // what held its room
    slot.appendChild(inner);
    stayAtStart(scroller);
    words = { name: name, count: count, link: link, notes: notes, note: note, noteText: noteText };
    // Until it loads; then watch-rows.js starts every row it finds.
    if (window.MMWatch.rows) window.MMWatch.rows.init(viewport);
  }

  /* While it opens it cuts its cards off, and their shadows after. */
  function rest() {
    opening = setTimeout(function () { slot.classList.add('is-resting'); }, starting ? 0 : core.tokenMs('--dur-slow', 250));
  }

  function open() {
    if (slot.classList.contains('is-open')) return;
    slot.hidden = false;
    if (!starting) void slot.offsetWidth; // so that it opens from nothing
    slot.classList.add('is-open');
    rest();
  }

  function close() {
    if (!inner && !slot.hidden) {
      // It came with the page and has gone since.
      slot.textContent = '';
      slot.classList.remove('is-open', 'is-resting');
      slot.hidden = true;
    }
    if (!inner || closing) return;
    passOn(slot);
    clearTimeout(opening);
    slot.classList.remove('is-resting');
    void slot.offsetWidth;
    slot.classList.remove('is-open');
    closing = setTimeout(function () {
      closing = null;
      inner.remove();
      inner = scroller = words = calm = null;
      slot.hidden = true;
    }, core.reduceMotion() ? 0 : core.tokenMs('--dur-slow', 250));
  }

  function heading(state, list) {
    var busy = !list.length || list.some(function (item) { return !playable(item); });
    var total = list.length;
    var name = busy ? 'Downloading' : 'Ready';
    setText(words.name, name);
    setText(words.count, list.length ? String(total) : '');
    words.count.hidden = !list.length;
    words.link.setAttribute('aria-label', name + ', ' + (list.length ? total : 'nothing') + ', see all in Downloads');
    scroller.setAttribute('aria-label', name);
    var outage = state.lost ? 'Can’t reach mediaman' : state.outage.replace("'", '’');
    var held = state.lost || list.some(function (item) { return item.held; });
    showNote(!outage ? '' : (state.signedOut ? 'You’re signed out.' : outage + ' right now.') + (held ? ' This is how it last was.' : ''));
  }

  /* It opens and closes with what is below it; on its way out it is not read any more. */
  function showNote(text) {
    var row = words;
    var on = row.notes.classList.contains('is-on');
    if (text) setText(row.noteText, text);
    if (!!text === on) return;
    clearTimeout(noting);
    row.note.inert = !text;
    if (text) {
      row.note.hidden = false;
      void row.notes.offsetWidth;
    } else noting = setTimeout(function () { row.note.hidden = true; }, core.reduceMotion() ? 0 : core.tokenMs('--dur-slow', 250));
    row.notes.classList.toggle('is-on', !!text);
  }

  /* A row that snaps goes with the card it stood at when others come before it. One at its
     start stays there: nothing snaps until it is moved. */
  function stayAtStart(row) {
    if (staying.has(row)) return;
    staying.add(row);
    var resting = null;
    function rest() { row.classList.toggle('is-still', row.scrollLeft <= AT_START_PX); }
    function moving() {
      clearTimeout(resting);
      row.classList.remove('is-still');
    }
    function restIn(ms) {
      clearTimeout(resting);
      resting = setTimeout(rest, ms);
    }
    function released() { restIn(REST_MS); }
    ['touchstart', 'pointerdown'].forEach(function (name) { row.addEventListener(name, moving, { passive: true }); });
    ['touchend', 'touchcancel', 'pointerup'].forEach(function (name) { row.addEventListener(name, released, { passive: true }); });
    row.addEventListener('wheel', function () { moving(); released(); }, { passive: true });
    row.addEventListener('scroll', function () { restIn(SCROLLED_MS); }, { passive: true });
    rest();
  }

  /* The cards in the order of *list*, moving only those out of place. */
  function order(list) {
    var active = document.activeElement;
    var next = scroller.firstElementChild;
    list.forEach(function (item) {
      var node = cards[item.key].node;
      while (next && next.classList.contains('is-leaving')) next = next.nextElementSibling;
      if (node === next) next = next.nextElementSibling;
      else scroller.insertBefore(node, next);
    });
    if (active && document.activeElement !== active && scroller.contains(active)) active.focus({ preventScroll: true });
  }

  function draw(state) {
    last = state;
    soon = state.soon || 0;
    var own = state.items.filter(function (item) { return item.mine === true; });
    var held = {};
    own.forEach(function (item) { held[item.key] = true; });
    Object.keys(landed).forEach(function (key) { if (!held[key]) delete landed[key]; });
    var list = own.filter(function (item) {
      if (item.state !== 'ready') delete landed[item.key];
      if (item.state === 'ready' && item.finished_at && Date.now() / 1000 - item.finished_at > CARD_S) return false;
      return !landed[item.key];
    });
    var there = {};
    list.forEach(function (item) { there[item.key] = true; });
    var going = Object.keys(cards).filter(function (key) { return !there[key]; });
    // With nothing left the row goes, unless downloads are set up: then it stays as its slim card.
    var whole = !list.length && !setUp;
    // Before the rest is put in order round them, and so that the focus goes to none of them.
    if (!whole) going.forEach(function (key) { cards[key].node.classList.add('is-leaving'); });
    function letGo() {
      going.forEach(function (key) {
        if (!cards[key]) return;
        // Its minute ran out between two answers.
        if (cards[key].item.state === 'ready') land(key, whole);
        else drop(key, whole);
      });
    }
    if (whole) { letGo(); close(); return; }
    if (closing) comeBack();
    // The row the page came with is open, but none of its cards are there yet.
    var isNew = !inner || !slot.classList.contains('is-open');
    if (!inner) buildRow();
    if (!list.length) {
      showCalm(isNew, !!(state.lost || state.outage), own.length < state.items.length);
      tellSoon();
      letGo();
      sole();
      heading(state, list);
      open();
      return;
    }
    if (calm) { calm.remove(); calm = null; }
    var play = isNew ? null : core.flip(toArray(scroller.children));
    var ready = [];
    list.forEach(function (item) {
      var card = cards[item.key];
      var was = card && card.item.state;
      if (!card) {
        card = cards[item.key] = { node: build(item), item: null, timer: null };
        if (!isNew) core.fadeIn(card.node);
      }
      patch(card, item, state.lost);
      if (playable(item) && was && was !== 'ready') ready.push(item.title);
    });
    say(ready);
    order(list);
    letGo();
    sole();
    heading(state, list);
    if (play) play();
    open();
  }

  /* ── Nothing downloading ── */

  /* *down*: what downloads cannot be told, so nobody is told that nothing downloads. *others*:
     somebody else's downloads, which this row does not show. */
  function showCalm(isNew, down, others) {
    if (!calm) buildCalm(isNew);
    calm.classList.toggle('is-down', down);
    var idle = others ? 'Nothing of yours downloading' : 'Nothing downloading';
    setText(calm.querySelector('.dw__title'), down ? 'Downloads not updating' : idle);
    var mark = calm.querySelector('.dw__calm-ico');
    var glyph = down ? 'i-triangle-exclamation' : 'i-check';
    if (mark.getAttribute('data-icon') !== glyph) {
      mark.textContent = '';
      mark.appendChild(icon(glyph));
      mark.setAttribute('data-icon', glyph);
    }
  }

  function buildCalm(isNew) {
    calm = el('article', 'watch-card dw dw--calm');
    var link = calm.appendChild(el('a', 'dw__link'));
    link.setAttribute('href', HREF);
    link.setAttribute('data-dl-open', '');
    var mark = link.appendChild(el('span', 'dw__calm-ico'));
    mark.setAttribute('aria-hidden', 'true');
    var text = link.appendChild(el('span', 'dw__text'));
    text.appendChild(el('span', 'dw__title'));
    text.appendChild(el('span', 'dw__line'));
    var go = link.appendChild(el('span', 'dw__calm-go'));
    go.setAttribute('aria-hidden', 'true');
    go.appendChild(icon('i-chevron-right'));
    scroller.appendChild(calm);
    if (!isNew) core.fadeIn(calm);
  }

  function tellSoon() {
    if (calm) setText(calm.querySelector('.dw__line'), soon ? soon + ' coming soon' : '');
  }

  function hearAll(data) {
    if (!data || !Array.isArray(data.upcoming)) return;
    soon = data.upcoming.length;
    tellSoon();
  }

  function say(titles) {
    if (!titles.length) return;
    var end = titles.length > 1 ? ' and ' + titles[titles.length - 1] + ' are' : ' is';
    setText(said, (titles.length > 1 ? titles.slice(0, -1) : titles).join(', ') + end + ' ready to watch');
    clearTimeout(saying);
    saying = setTimeout(function () { setText(said, ''); }, SAID_MS);
  }

  /* Something to show again before the row has closed: what it closed with is gone. */
  function comeBack() {
    clearTimeout(closing);
    closing = null;
    toArray(scroller.children).forEach(function (n) { n.remove(); });
    Object.keys(cards).forEach(function (key) { scroller.appendChild(cards[key].node); });
    if (calm) scroller.appendChild(calm);
    slot.classList.add('is-open');
    rest();
  }

  function sole() {
    if (!scroller) return;
    var nodes = toArray(scroller.children).filter(function (n) { return !n.classList.contains('is-leaving'); });
    nodes.forEach(function (n) { n.classList.toggle('is-sole', nodes.length === 1); });
  }

  /* ── Leaving ── */

  function controlOf(row) {
    return row && row.querySelector('.watch-row__scroll a[href], .watch-row__scroll button');
  }

  /* The first control of the next row on the page, or of the one before. */
  function besides() {
    var found = null;
    ['nextElementSibling', 'previousElementSibling'].forEach(function (way) {
      for (var n = slot[way]; n && !found; n = n[way]) {
        if (n.getClientRects().length) found = controlOf(n);
      }
    });
    return found;
  }

  /* The focus, when *node* has it, goes to the card nearest to it that stays, else out of the row. */
  function passOn(node) {
    if (!node.contains(document.activeElement)) return;
    function stays(n) { return !n.classList.contains('is-leaving'); }
    var all = node === slot ? [] : toArray(scroller.children);
    var at = all.indexOf(node);
    var to = all.slice(at + 1).filter(stays)[0] || all.slice(0, Math.max(0, at)).filter(stays).pop();
    var control = to ? to.querySelector('.dw__link') : besides();
    if (control) core.focusSoftly(control);
  }

  /* Take a card out; with the whole row closing it goes with that. */
  function drop(key, withRow) {
    var card = cards[key];
    if (!card) return;
    delete cards[key];
    clearTimeout(card.timer);
    if (withRow) return;
    var node = card.node;
    node.classList.add('is-leaving');
    passOn(node);
    function gone() {
      passOn(node);
      node.remove();
      sole();
    }
    if (core.reduceMotion() || !node.animate || !onScreen(node)) { gone(); return; }
    var gap = parseFloat(getComputedStyle(scroller).columnGap) || 0;
    var away = -(node.getBoundingClientRect().width + gap) + 'px';
    node.animate([{ opacity: 1, marginRight: 0 }, { opacity: 0, marginRight: away }],
      { duration: core.cardExit().total, easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' }).onfinish = gone;
  }

  /* To be seen: not under a title, a grid or another tab. */
  function onScreen(node) {
    if (document.hidden || !node.getClientRects().length || document.documentElement.classList.contains('has-ttl')) return false;
    var box = node.getBoundingClientRect();
    return box.bottom > 0 && box.top < window.innerHeight;
  }

  function recentRow() {
    var row = document.querySelector('.watch-row[data-row-id="recent"]');
    return row && row.querySelector('.watch-row__scroll');
  }

  /* The markup of _watch_card.html's card(). */
  function recentCard(item) {
    var card = el('article', 'watch-card');
    var link = card.appendChild(el('a', 'watch-card__link'));
    link.setAttribute('href', core.safePath(item.href));
    link.setAttribute('data-title-ref', item.ref);
    link.setAttribute('data-kind', item.kind === 'movie' ? 'movie' : 'show');
    var poster = link.appendChild(el('span', 'watch-card__poster'));
    var src = core.safePath(item.poster_url);
    if (src) {
      var img = poster.appendChild(el('img', 'is-loaded'));
      img.setAttribute('src', src);
      img.setAttribute('alt', '');
      img.setAttribute('data-broken-on-error', '');
    }
    poster.appendChild(el('span', 'watch-card__title', item.title));
    poster.appendChild(el('span', 'watch-badge watch-badge--new', 'New'));
    link.appendChild(el('span', 'watch-card__sub', item.kind === 'movie' ? 'Movie' : 'TV'));
    core.addMarks(card, poster, item);
    return card;
  }

  function source(ref) { return /^tmdb-/.test(ref) ? 'tmdb' : 'library'; }

  /* Whether *card* is of *item*'s title: its ref, or where one has the library's and the
     other TMDB's, its name and kind. */
  function isOf(card, item) {
    var link = card.querySelector('[data-title-ref]');
    if (!link || card.classList.contains('is-kept') || card.classList.contains('is-gone')) return false;
    var ref = link.getAttribute('data-title-ref');
    if (ref === item.ref) return true;
    var title = card.querySelector('.watch-card__title');
    return source(ref) !== source(item.ref) && /^(tmdb-)?movie-/.test(ref) === (item.kind === 'movie') &&
      !!title && title.textContent.trim().toLowerCase() === item.title.trim().toLowerCase();
  }

  /* Put *item* at the front of Recently added and return its card, or null: the
     page has no such row, or what is done has no title. */
  function intoRecent(item) {
    var row = recentRow();
    if (!row || !REF_RE.test(item.ref || '')) return null;
    var there = toArray(row.children).filter(function (n) { return isOf(n, item); })[0];
    if (there && there === row.firstElementChild) return there;
    var card = there || recentCard(item);
    // A title it no longer shows, such as one dismissed, stays as it is.
    if (!there && !window.MMWatch.rowsLoad.add(row.parentNode, card)) return null;
    stayAtStart(row);
    var play = core.flip(toArray(row.children).slice(0, 12));
    var at = row.scrollLeft;
    var using = at > 2 || row.contains(document.activeElement);
    var snap = row.style.scrollSnapType;
    row.style.scrollSnapType = 'none';
    row.insertBefore(card, row.firstElementChild);
    // Whoever is further along the row stays where they are.
    if (!using) row.scrollLeft = 0;
    else if (!there) row.scrollLeft = at + card.offsetWidth + (parseFloat(getComputedStyle(row).columnGap) || 0);
    row.style.scrollSnapType = snap;
    if (!using) play();
    return card;
  }

  /* What is done goes to Recently added, its poster across the page. */
  function land(key, withRow) {
    var card = cards[key];
    if (!card || card.item.state !== 'ready') return;
    landed[key] = true;
    if (!playable(card.item)) { drop(key, withRow); return; }
    var item = card.item;
    var node = card.node;
    var poster = node.querySelector('.dw__pic');
    var from = onScreen(node) && poster.getAttribute('src') ? poster.getBoundingClientRect() : null;
    var had = node.contains(document.activeElement);
    var there = intoRecent(item);
    var to = there && there.querySelector('.watch-card__poster');
    if (had && withRow && there) core.focusSoftly(there.querySelector('.watch-card__link'));
    if (from && to && !core.reduceMotion() && node.animate) fly(poster, from, to, there);
    drop(key, withRow);
  }

  function fly(poster, from, to, card) {
    /* Where it lands: no further down than just off the screen. */
    function place() {
      var r = to.getBoundingClientRect();
      return { left: r.left, top: Math.min(r.top, window.innerHeight + 20), width: r.width, height: r.height };
    }
    var end = place();
    var ghost = el('img', 'dw-fly');
    ghost.setAttribute('src', poster.getAttribute('src'));
    ghost.setAttribute('alt', '');
    ['left', 'top', 'width', 'height'].forEach(function (name) { ghost.style.setProperty(name, end[name] + 'px'); });
    document.body.appendChild(ghost);
    to.style.setProperty('opacity', '0');
    poster.style.setProperty('opacity', '0');
    /* The page moves under it: the row it left closes, a second poster lands, somebody scrolls. */
    function follow() {
      if (!ghost.parentNode) return;
      var at = place();
      ghost.style.setProperty('translate', at.left - end.left + 'px ' + (at.top - end.top) + 'px');
      window.requestAnimationFrame(follow);
    }
    window.requestAnimationFrame(follow);
    function arrive() {
      if (!ghost.parentNode) return;
      ghost.remove();
      to.style.removeProperty('opacity');
      card.classList.add('is-new');
      setTimeout(function () { card.classList.remove('is-new'); }, SWEEP_MS);
    }
    ghost.animate([
      { transform: 'translate(' + (from.left - end.left) + 'px,' + (from.top - end.top) + 'px) scale(' + from.width / end.width + ',' + from.height / end.height + ')' },
      { transform: 'none' }
    ], { duration: FLY_MS, easing: FLY_EASE });
    setTimeout(arrive, FLY_MS);
  }

  window.MMWatch.downloading = {
    picture: core.safePath,
    line: function (item) { return says(item).join(''); },
    ref: refOf,
    href: hrefOf,
    /* A card's top as the row draws it, for the grid; paint() draws it anew. */
    card: function (item) {
      var node = build(item);
      paint(node, item, false);
      return node;
    },
    paint: paint,
    items: function () { return last ? last.items : []; },
    hearAll: hearAll
  };
  window.MM.downloading.subscribe(draw);
  starting = false;
})();
