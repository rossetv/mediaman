/* Watch: the top picks, one row of large ranked cards over Recommended's grid. The row holds
 * as many as fit the screen's width, never more, and is laid out again as that changes; nothing
 * in it moves by itself. A card pointed at (after a breath) or reached by the keyboard grows into
 * its preview: its picture, facts, why it is a pick, then Download, More info, Seen it and the
 * thumbs. Down arrow goes into the preview's buttons, Up or Esc comes back; left and right go
 * between them. On a touch screen a tap opens the title, as any card does. On MMWatch.topPicks:
 *
 *   node(items, how)  the row of picks of /api/watch/recommended, best first, or null for none.
 *                how.shown(refs): told the pick refs the row shows, each time they change;
 *                how.more: the heading of what follows the row.
 *   stop(root)   the rows in *root*, about to be taken off the page, stop listening
 *
 * Its buttons are the spotlight's (watch/spotlight.js). Needs watch/core.js, watch/browse.js and
 * watch/spotlight.js; watch-rows.js, watch/detail.js and ratings.js where loaded.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var el = core.el;
  var safePath = core.safePath;
  var parts = watch.spotlight.parts;

  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var TMDB_RE = /^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var MOST = 10; // the most the row is given; it shows as many as fit
  var HOVER_MS = 380; // a breath before a card pointed at grows
  var NEXT_MS = 60; // from one grown card to the next
  var CLOSE_MS = 140;
  var PEEK_MIN = 340;
  var PEEK_MAX = 440;
  var EDGE = 12; // px from the screen's edges the preview keeps

  var live = []; // what each row on the page listens to, and how it stops
  var made = 0;

  function canHover() { return window.matchMedia('(hover: hover) and (pointer: fine)').matches; }

  /* The rows within *root*, as it is emptied, stop following the page. */
  function stop(root) {
    live.filter(function (l) { return root.contains(l.node); }).forEach(function (l) { l.off(); });
  }

  /* A button of the spotlight's, at this row's size. */
  function small(b) {
    if (b && b.classList) b.classList.remove('btn--lg');
    return b;
  }

  function rating(item) {
    var ratings = window.MM.ratings;
    var ref = TMDB_RE.test(item.tmdb_ref || '') ? item.tmdb_ref : '';
    if (!ratings || !ref) return null;
    ratings.know(ref, typeof item.level === 'number' ? item.level : null, [item.pick_ref]);
    var set = ratings.mount(ref);
    set.node.classList.add('rec-peek__rate');
    return set.node;
  }

  /* ── The preview ── */

  /* A pick's preview: *rank* its place in the row. */
  function preview(item, rank, link) {
    var box = el('div', 'rec-peek__in');
    var pic = box.appendChild(el('div', 'rec-peek__pic'));
    pic.setAttribute('data-tint', String(core.tint(item.title)));
    var wide = safePath(item.backdrop_url);
    var tall = safePath(item.poster_url);
    if (wide || tall) {
      var img = el('img', wide ? '' : 'is-tall');
      img.setAttribute('src', wide ? parts.sized(wide, 'w780') : tall);
      img.setAttribute('alt', '');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      pic.appendChild(img);
    }
    if (rank) pic.appendChild(rankChip(rank));
    var body = box.appendChild(el('div', 'rec-peek__body'));
    var title = body.appendChild(el('h3', 'rec-peek__title'));
    title.appendChild(parts.titleLink('rec-peek__link', item, item.title));
    var facts = body.appendChild(el('p', 'rec-peek__facts'));
    var kind = item.kind === 'movie' ? 'Movie' : 'TV';
    facts.appendChild(el('span', null, typeof item.year === 'number' ? kind + ' · ' + item.year : kind));
    var scores = core.scores(item);
    if (scores) {
      scores.className = 'rec-peek__scores';
      facts.appendChild(scores);
    }
    if (item.reason) body.appendChild(el('p', 'rec-peek__why', item.reason));
    var acts = body.appendChild(el('div', 'rec-peek__acts'));
    var get = small(parts.download(item, link));
    [get, small(parts.more(item)), small(parts.seen(item))].forEach(function (n) { if (n) acts.appendChild(n); });
    if (get.wake) get.wake();
    var rate = rating(item);
    if (rate) {
      var foot = body.appendChild(el('div', 'rec-peek__foot'));
      foot.appendChild(rate);
      foot.appendChild(el('span', 'rec-peek__only', 'Only you see this.'));
    }
    return box;
  }

  function rankChip(rank) {
    var chip = el('span', 'rec-rank' + (rank === 1 ? ' rec-rank--top' : ''));
    chip.appendChild(el('span', 'sr-only', 'Number '));
    chip.appendChild(document.createTextNode(String(rank)));
    return chip;
  }

  /* The preview's buttons, in the order the arrows go through them. */
  function stops(peek) {
    return core.toArray(peek.querySelectorAll('.rec-peek__acts > .btn, .rec-peek__foot button')).filter(function (b) {
      return b.getAttribute('aria-hidden') !== 'true';
    });
  }

  /* ── The row ── */

  /* How many of *count* cards like *card* fit *scroller*'s width. A card is counted at its basis:
     those shown grow past it to fill the row between them. */
  function fitting(scroller, card, count) {
    var style = getComputedStyle(scroller);
    var inner = scroller.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    var width = parseFloat(getComputedStyle(card).flexBasis) || card.getBoundingClientRect().width;
    var gap = parseFloat(style.columnGap) || 0;
    if (!(width > 0)) return count;
    return Math.max(1, Math.min(count, Math.floor((inner + gap + 0.5) / (width + gap))));
  }

  function node(items, how) {
    how = how || {};
    var list = (items || []).filter(function (item) {
      return item && PICK_RE.test(item.pick_ref || '') && item.title;
    }).slice(0, MOST);
    if (!list.length) return null;
    var ids = 'rec-top-' + (++made) + '-';
    var box = el('section', 'rec-top');
    box.setAttribute('aria-labelledby', ids + 'title');
    var head = box.appendChild(el('div', 'rec-top__head'));
    var h = head.appendChild(el('h2', 'rec-top__title', 'Top picks for you'));
    h.id = ids + 'title';
    head.appendChild(el('p', 'rec-top__hint rec-top__hint--hover', 'Point at one, or arrow to it, to see why it’s here and what you can do.'));
    head.appendChild(el('p', 'rec-top__hint rec-top__hint--touch', 'Tap one to see why it’s here and what you can do.'));
    var row = box.appendChild(el('div', 'watch-row rec-top__row'));
    var viewport = row.appendChild(el('div', 'watch-row__viewport'));
    var scroller = viewport.appendChild(el('div', 'watch-row__scroll'));
    scroller.setAttribute('tabindex', '0');
    scroller.setAttribute('role', 'region');
    scroller.setAttribute('aria-label', 'Top picks for you');
    var cards = list.map(function (item, i) {
      var card = watch.browse.card(Object.assign({}, item, { new: false }));
      if (!card) return null;
      card.classList.add('rec-top__card');
      var link = card.querySelector('.watch-card__link');
      link.setAttribute('aria-label', item.title + ', number ' + (i + 1) + ' of your top picks');
      // The title it opens is named by this, not by the label above.
      link.setAttribute('data-title', item.title);
      link.setAttribute('aria-describedby', ids + 'keys');
      card.querySelector('.watch-card__poster').appendChild(rankChip(i + 1));
      var img = card.querySelector('.watch-card__poster > img');
      if (img) img.removeAttribute('loading');
      return { card: card, link: link, item: item, rank: i + 1 };
    }).filter(Boolean);
    if (!cards.length) return null;
    var keys = box.appendChild(el('p', 'sr-only', 'Down arrow opens its buttons; up arrow or Escape comes back.'));
    keys.id = ids + 'keys';
    keys.hidden = true;
    var more = null;
    if (how.more) {
      more = box.appendChild(el('div', 'rec-top__more'));
      more.appendChild(el('h2', 'rec-top__more-title', how.more));
      more.appendChild(el('p', 'rec-top__more-count'));
    }

    var shown = 0;
    function lay() {
      if (!scroller.isConnected || !scroller.clientWidth) return;
      var fit = fitting(scroller, cards[0].card, cards.length);
      if (fit === shown) return;
      shown = fit;
      cards.forEach(function (c, i) {
        if (i < fit && c.card.parentNode !== scroller) scroller.appendChild(c.card);
        else if (i >= fit && c.card.parentNode) c.card.remove();
      });
      if (peek.for && !scroller.contains(peek.for)) hide();
      var refsShown = cards.slice(0, fit).map(function (c) { return c.item.pick_ref; });
      if (how.shown) how.shown(refsShown);
    }
    cards.forEach(function (c) { scroller.appendChild(c.card); });
    if (watch.rows) watch.rows.init(viewport);

    /* ── Its preview ── */
    var peek = { node: el('div', 'rec-peek'), for: null, timer: null, closing: null, keyboard: false };
    peek.node.setAttribute('role', 'group');
    peek.node.setAttribute('inert', '');
    function cardOf(link) { return cards.filter(function (c) { return c.link === link; })[0]; }

    function show(link, keyboard) {
      var c = cardOf(link);
      if (!c || !link.isConnected) return;
      if (peek.for === link && peek.node.classList.contains('is-open')) return;
      watch.spotlight.stop(peek.node);
      peek.node.textContent = '';
      peek.node.appendChild(preview(c.item, c.rank, link));
      peek.for = link;
      peek.keyboard = keyboard;
      if (!peek.node.isConnected) document.body.appendChild(peek.node);
      var poster = link.querySelector('.watch-card__poster').getBoundingClientRect();
      var vw = document.documentElement.clientWidth;
      var w = Math.min(Math.max(poster.width * 2.15, PEEK_MIN), PEEK_MAX, vw - 2 * EDGE);
      peek.node.style.setProperty('--peek-w', w + 'px');
      var left = Math.max(EDGE, Math.min(poster.left + poster.width / 2 - w / 2, vw - EDGE - w));
      var area = core.clearArea();
      var high = peek.node.offsetHeight || w * 0.5625 + 230;
      var top = poster.top - 18;
      if (top + high > area.bottom - 8) top = area.bottom - 8 - high;
      top = Math.max(top, area.top + 8);
      peek.node.style.left = (left + window.scrollX) + 'px';
      peek.node.style.top = (top + window.scrollY) + 'px';
      peek.node.style.setProperty('--peek-ox', (poster.left + poster.width / 2 - left) + 'px');
      peek.node.style.setProperty('--peek-oy', (poster.top - top + poster.height / 3) + 'px');
      peek.node.setAttribute('aria-label', c.item.title + ', preview');
      peek.node.removeAttribute('inert');
      requestAnimationFrame(function () { if (peek.for === link) peek.node.classList.add('is-open'); });
    }

    function hide() {
      clearTimeout(peek.timer);
      clearTimeout(peek.closing);
      if (!peek.for) return;
      peek.for = null;
      peek.node.classList.remove('is-open');
      peek.node.setAttribute('inert', '');
    }

    function back() {
      var link = peek.for;
      if (link) link.focus({ preventScroll: true });
    }

    scroller.addEventListener('pointerover', function (e) {
      if (!canHover()) return;
      var link = e.target.closest('.watch-card__link');
      if (!link) return;
      clearTimeout(peek.closing);
      if (peek.for === link) return;
      clearTimeout(peek.timer);
      peek.timer = setTimeout(function () { show(link, false); }, peek.for ? NEXT_MS : HOVER_MS);
    });
    peek.node.addEventListener('pointerover', function () { clearTimeout(peek.closing); });
    function leave(e) {
      if (!canHover() || peek.keyboard) return;
      var to = e.relatedTarget;
      if (to && to.closest && (peek.node.contains(to) || (to.closest('.watch-card__link') && scroller.contains(to)))) return;
      clearTimeout(peek.timer);
      clearTimeout(peek.closing);
      peek.closing = setTimeout(function () { if (!peek.node.contains(document.activeElement)) hide(); }, CLOSE_MS);
    }
    scroller.addEventListener('pointerout', leave);
    peek.node.addEventListener('pointerout', leave);

    scroller.addEventListener('focusin', function (e) {
      var link = e.target.closest('.watch-card__link');
      if (!link || !link.matches(':focus-visible')) return;
      clearTimeout(peek.timer);
      // A beat after the focus, so the row has brought the card into view first.
      peek.timer = setTimeout(function () { if (document.activeElement === link) show(link, true); }, 40);
    });
    function focusLeft(e) {
      var to = e.relatedTarget;
      if (!peek.for || (to && (to === peek.for || peek.node.contains(to)))) return;
      if (e.target !== peek.for && !peek.node.contains(e.target)) return;
      hide();
    }
    scroller.addEventListener('focusout', focusLeft);
    peek.node.addEventListener('focusout', focusLeft);

    scroller.addEventListener('keydown', function (e) {
      var link = e.target.closest('.watch-card__link');
      if (!link) return;
      if (e.key === 'ArrowDown') {
        if (peek.for !== link) show(link, true);
        var first = stops(peek.node)[0];
        if (first) {
          e.preventDefault();
          e.stopPropagation();
          first.focus({ preventScroll: true });
        }
      } else if (e.key === 'Escape' && peek.for) {
        e.preventDefault();
        hide();
      }
    });
    peek.node.addEventListener('keydown', function (e) {
      var all = stops(peek.node);
      var at = all.indexOf(e.target);
      if (e.key === 'ArrowUp' || e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        back();
      } else if ((e.key === 'ArrowRight' || e.key === 'ArrowLeft') && at >= 0) {
        e.preventDefault();
        e.stopPropagation();
        var to = all[at + (e.key === 'ArrowRight' ? 1 : -1)];
        if (to) to.focus({ preventScroll: true });
      } else if (e.key === 'Tab') {
        var from = peek.for;
        if (!from) return;
        e.preventDefault();
        from.focus({ preventScroll: true });
      }
    });
    // A press that opens the title or another layer closes the preview under it.
    peek.node.addEventListener('click', function (e) {
      if (!e.target.closest('a[href], .rec-spot__get')) return;
      setTimeout(function () {
        // Closed, it would drop the focus to the page: the card it is of takes it, and stays shut.
        if (peek.node.contains(document.activeElement)) back();
        hide();
      });
    });
    function scrolled() {
      if (!peek.for) return;
      if (peek.keyboard && document.activeElement === peek.for) {
        var link = peek.for;
        hide();
        clearTimeout(peek.timer);
        peek.timer = setTimeout(function () { if (document.activeElement === link) show(link, true); }, 160);
      } else if (!peek.node.contains(document.activeElement)) hide();
    }
    window.addEventListener('scroll', scrolled, { passive: true });
    // Laid out in the next frame: the cards it moves change the row's height, which it watches.
    var watching = window.ResizeObserver ? new window.ResizeObserver(function () { requestAnimationFrame(lay); }) : null;
    if (!watching) window.addEventListener('resize', lay);
    if (watching) watching.observe(scroller);

    function off() {
      hide();
      if (watching) watching.disconnect();
      window.removeEventListener('scroll', scrolled);
      window.removeEventListener('resize', lay);
      watch.spotlight.stop(peek.node);
      peek.node.remove();
      live = live.filter(function (l) { return l.node !== box; });
    }
    live.push({ node: box, off: off });
    box.relayout = function () { shown = 0; lay(); };
    box.setMore = function (left) {
      if (!more) return;
      more.hidden = !(left > 0);
      more.querySelector('.rec-top__more-count').textContent = left > 0 ? left + ' more, best first' : '';
    };
    // The caller puts it on the page before the next frame; laid out in that frame, it is never
    // painted with more cards than fit, as it would be were the observer waited for.
    requestAnimationFrame(lay);
    return box;
  }

  watch.topPicks = { node: node, stop: stop };
})();
