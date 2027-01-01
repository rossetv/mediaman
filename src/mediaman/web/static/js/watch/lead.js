/* Watch home: the lead. A title at its foot, touched, takes the lead: its picture comes in over
 * the one there and its words and buttons take their place. Touched again it opens, as a card
 * does; a mouse or a key follows its link at once. The lead never changes by itself; watch/marks.js
 * may put the server's in its place, and a title that was deleted or dismissed leaves the foot, and
 * the lead to the next one there. On window.MMWatch.lead.
 * Needs core/api.js and watch/core.js.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;
  var LEAVE_MS = 450; // past the picture's fade, for a transition that never ends

  /* *atOnce*: with nothing fading. */
  function take(lead, link, atOnce) {
    var body = lead.querySelector(':scope > .watch-banner__body');
    var made = lead.querySelector('template[data-lead-of="' + link.getAttribute('data-lead') + '"]');
    if (!made || !body) return;
    // The pictures of the lead, as hero.pictures() draws them: all before its words.
    var old = core.toArray(lead.children).filter(function (n) {
      return n !== body && !n.classList.contains('watch-lead__dock');
    });
    var parts = made.content.cloneNode(true);
    var words = parts.querySelector('.watch-banner__body');
    var still = atOnce || core.reduceMotion();
    var fresh = core.toArray(parts.childNodes).filter(function (n) { return n !== words; });
    // After the old ones, so the new picture comes in over them.
    fresh.forEach(function (n) { lead.insertBefore(n, body); });
    old.forEach(function (n) {
      if (still || n.nodeType !== 1 || n.tagName !== 'IMG') { n.remove(); return; }
      n.classList.add('is-leaving');
      setTimeout(function () { n.remove(); }, LEAVE_MS);
    });
    function put() {
      body.textContent = '';
      core.toArray(words.childNodes).forEach(function (n) { body.appendChild(n); });
      body.classList.remove('is-out');
    }
    if (still) put();
    else {
      body.classList.add('is-out');
      setTimeout(put, 180);
    }
    if (made.hasAttribute('data-dismiss')) lead.setAttribute('data-dismiss-ref', made.getAttribute('data-dismiss'));
    else lead.removeAttribute('data-dismiss-ref');
    core.toArray(lead.querySelectorAll('.watch-lead__go')).forEach(function (other) {
      var on = other === link;
      if (on) other.setAttribute('aria-current', 'true');
      else other.removeAttribute('aria-current');
    });
    name(lead);
  }

  /* The names that go by which title the lead shows: each card's button, which does nothing for
     that one, and on a touch screen the card itself, where a tap does not play it. */
  function name(lead) {
    var touch = window.matchMedia('(hover: none)').matches;
    linksOf(lead).forEach(function (link) {
      var on = link.getAttribute('aria-current') === 'true';
      if (touch) link.setAttribute('aria-label', link.getAttribute('data-said') + (on ? ', in the lead' : ', show it in the lead'));
      var show = link.parentNode.querySelector('.watch-lead__show');
      if (!show) return;
      var title = link.getAttribute('data-title');
      show.setAttribute('aria-label', on ? title + ', in the lead' : 'Show ' + title + ' in the lead');
      if (on) show.setAttribute('aria-disabled', 'true');
      else show.removeAttribute('aria-disabled');
    });
  }

  function linksOf(lead) { return core.toArray(lead.querySelectorAll('.watch-lead__go')); }

  function count(lead) {
    var said = lead.querySelector('.watch-lead__count');
    said.textContent = said.textContent.replace(/^\d+/, linksOf(lead).length);
  }

  /* *link*'s card leaves the foot, and the lead to the first one left there; with none left the
     foot goes too. Returns what puts it back, and a card to give the focus to. */
  function drop(lead, link) {
    var dock = lead.querySelector('.watch-lead__dock');
    var left = linksOf(lead).filter(function (a) { return a !== link; });
    var led = link.getAttribute('aria-current') === 'true';
    if (led && left.length) take(lead, left[0], true);
    var at = Number(link.getAttribute('data-lead'));
    var made = lead.querySelector('template[data-lead-of="' + at + '"]');
    var card = link.closest('.watch-lead__th');
    var row = card.parentNode;
    made.remove();
    card.remove();
    if (left.length) count(lead);
    else {
      dock.remove();
      lead.removeAttribute('data-lead-dock');
    }
    return { beside: left[0] || null, undo: function () {
      // Every other card may have gone since, and the foot with them.
      if (!dock.parentNode) {
        lead.appendChild(dock);
        lead.setAttribute('data-lead-dock', '');
      }
      var there = linksOf(lead);
      var next = there.filter(function (a) { return Number(a.getAttribute('data-lead')) > at; })[0];
      // One card alone is the lead's: another may have taken it while this one was out.
      if (there.some(function (a) { return a.getAttribute('aria-current') === 'true'; })) link.removeAttribute('aria-current');
      row.insertBefore(card, next ? next.closest('.watch-lead__th') : null);
      dock.appendChild(made);
      count(lead);
      // Not over a title chosen since.
      if (led && left[0] && left[0].getAttribute('aria-current') === 'true') take(lead, link, true);
      else name(lead);
    } };
  }

  /* Put *now*, the card of the server's lead *fresh*, and its words in the place of *card* at
     the foot of *lead*, which does not show it. Returns what puts the old ones back, or null
     where they say and play the same. */
  function renew(lead, card, fresh, now) {
    var old = card.querySelector('.watch-lead__go');
    var link = now.querySelector('.watch-lead__go');
    function told(a) { return a.getAttribute('data-play') + a.getAttribute('data-said'); }
    if (told(old) === told(link)) return null;
    var at = old.getAttribute('data-lead');
    var made = lead.querySelector('template[data-lead-of="' + at + '"]');
    var words = document.importNode(fresh.querySelector('template[data-lead-of="' + link.getAttribute('data-lead') + '"]'), true);
    var put = document.importNode(now, true);
    words.setAttribute('data-lead-of', at);
    put.querySelector('.watch-lead__go').setAttribute('data-lead', at);
    card.replaceWith(put);
    made.replaceWith(words);
    name(lead);
    return function () {
      if (!put.isConnected) return;
      put.replaceWith(card);
      words.replaceWith(made);
      name(lead);
    };
  }

  /* The title *ref*, dismissed from Up next, leaves the foot of *lead*. Null if it is not there. */
  function leave(lead, ref) {
    var link = lead && linksOf(lead).filter(function (a) {
      return a.closest('.watch-lead__th').getAttribute('data-lead-dismiss') === ref;
    })[0];
    return link ? drop(lead, link) : null;
  }

  function gone(ref) {
    var lead = document.querySelector('.watch-lead[data-lead-dock]');
    if (!lead) return;
    var link = linksOf(lead).filter(function (a) { return a.getAttribute('data-title-ref') === ref; })[0];
    if (link) drop(lead, link);
  }

  /* Heard before detail.js, which folds away a lead of what was deleted. */
  document.addEventListener('mm:watch-admin', function (e) {
    var d = e.detail || {};
    if (d.phase !== 'done' || d.action !== 'delete') return;
    if (!d.showRk) { gone('movie-' + d.id); return; }
    // Some of the show's seasons may be left.
    window.MM.api.get('/api/watch/title/show-' + d.showRk).catch(function (err) {
      if (err && err.status === 404) gone('show-' + d.showRk);
    });
  });

  var pressed = '';
  document.addEventListener('pointerdown', function (e) { pressed = e.pointerType; }, true);

  function tap(type) { return type === 'touch' || type === 'pen'; }

  /* Whether the click *e* is a finger's or a pen's. WebKit calls a tap's click a mouse's, so the
     press before it is asked too; a key's click has no count, whatever was pressed last. */
  function touched(e) {
    return tap(e.pointerType) || (e.detail > 0 && tap(pressed));
  }

  document.addEventListener('click', function (e) {
    var show = e.target.closest && e.target.closest('.watch-lead[data-lead-dock] .watch-lead__show');
    if (show) {
      if (show.getAttribute('aria-disabled') !== 'true') take(show.closest('.watch-lead'), show.parentNode.querySelector('.watch-lead__go'));
      return;
    }
    var link = e.target.closest && e.target.closest('.watch-lead[data-lead-dock] .watch-lead__go');
    if (!link || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    // The one in the lead opens, as a card does.
    if (!touched(e) || link.getAttribute('aria-current') === 'true') return;
    e.preventDefault();
    take(link.closest('.watch-lead'), link);
  });

  var first = document.querySelector('.watch-lead[data-lead-dock]');
  if (first) name(first);

  window.MMWatch.lead = { leave: leave, renew: renew, name: name, touched: touched };
})();
