/* Watch home: the lead. A title at its foot, pressed, takes the lead: its picture comes in over
 * the one there and its words and buttons take their place. Pressed again it opens, as a card
 * does. The lead never changes by itself; watch/marks.js may put the server's in its place, and a
 * title that was deleted leaves the foot, and the lead to the next one there.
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
      var label = other.getAttribute('aria-label').replace(/, (in the lead|show it in the lead)$/, '');
      other.setAttribute('aria-label', label + (on ? ', in the lead' : ', show it in the lead'));
    });
  }

  function gone(ref) {
    var lead = document.querySelector('.watch-lead[data-lead-dock]');
    if (!lead) return;
    var links = core.toArray(lead.querySelectorAll('.watch-lead__go'));
    var link = links.filter(function (a) { return a.getAttribute('data-title-ref') === ref; })[0];
    if (!link) return;
    var left = links.filter(function (a) { return a !== link; });
    if (!left.length) {
      lead.querySelector('.watch-lead__dock').remove();
      lead.removeAttribute('data-lead-dock');
      return;
    }
    if (link.getAttribute('aria-current') === 'true') take(lead, left[0], true);
    lead.querySelector('template[data-lead-of="' + link.getAttribute('data-lead') + '"]').remove();
    link.closest('.watch-lead__th').remove();
    var count = lead.querySelector('.watch-lead__count');
    count.textContent = count.textContent.replace(/^\d+/, left.length);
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

  document.addEventListener('click', function (e) {
    var link = e.target.closest && e.target.closest('.watch-lead[data-lead-dock] .watch-lead__go');
    if (!link || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    // The one in the lead opens, as a card does.
    if (link.getAttribute('aria-current') === 'true') return;
    e.preventDefault();
    take(link.closest('.watch-lead'), link);
  });
})();
