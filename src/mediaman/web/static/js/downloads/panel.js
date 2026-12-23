/* The Downloads panel: one list that grows out of the header's chip, a sheet on a phone. It asks
 * for nothing itself: it draws what downloading.js last heard, as the chip does, so that both
 * always say the same. Open, it stands on a history entry of its own at the page's address, so
 * that the browser's Back shuts it and stays on the page. On MM.downloads.panel:
 *
 *   open(chip, admin, from)
 *                        it grows out of *chip*, which gets aria-expanded; shut by the keyboard,
 *                        the focus goes back to *from* (the link that was pressed) while that
 *                        shows, else to the chip, else, over a sheet that has the chip out of
 *                        reach, to where it was
 *   close(returnFocus)
 *   isOpen()
 *   returnTo(fn)         told once as the panel has gone, for what it was opened over
 *
 * Needs core/reach.js and dom.js, downloading.js, modal-a11y.js, nav.js for the drag, and say.js,
 * list.js and act.js beside it.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;

  var root = null;
  var parts = {};
  var list = null;
  var chip = null;
  var opener = null;
  var before = null; // what had the keyboard as it opened
  var solid = false; // the bar was solid as it opened, under a sheet
  var drops = []; // what lets go of a drag of the sheet under way
  var admin = false;
  var state = null; // what downloading.js last told
  var asOf = 0; // when mediaman last answered
  var order = []; // every row's id seen since the panel opened: none changes places, and one that comes back takes its own
  var errors = {}; // by id, why a press failed

  var phone = window.matchMedia('(max-width: 699.98px)');

  function isOpen() { return !!root && root.classList.contains('is-open'); }
  // A dialog over the panel holds it inert.
  function covered() { return !!root.inert; }

  // Whether the keyboard can be given to *node*, and be seen there.
  function reachable(node) {
    return !!node && node.isConnected && node.getClientRects().length > 0 &&
      getComputedStyle(node).visibility !== 'hidden' && !node.closest('[inert]');
  }

  function heard(news) {
    state = news;
    if (!news.lost) asOf = news.at || Date.now();
    draw();
  }

  /* The rows of *all* in their places: those that were there first, then the new ones. */
  function rows(all) {
    all.forEach(function (row) { if (order.indexOf(row.id) < 0) order.push(row.id); });
    return order.map(function (id) { return all.filter(function (row) { return row.id === id; })[0]; }).filter(Boolean);
  }

  function draw(quiet) {
    if (!isOpen()) return;
    var chipSays = (state && state.chip) || {};
    var lost = window.MM.reach.lost();
    // Lost while mediaman answers: it answers, but not this.
    var outage = state && state.signedOut ? 'signedout' : lost ? 'unreached' : state && state.lost ? 'unavailable' : chipSays.outage || '';
    var shown = rows((state && state.arriving) || []);
    var rate = admin && !outage && state && state.rate > 0 && shown.length ? window.MM.dom.rate(state.rate) : '';
    if (parts.rate.textContent !== rate) parts.rate.textContent = rate;
    list.draw({ rows: shown, looked: rows((state && state.looked) || []), setup: (state && state.setup) || '', admin: admin, outage: outage, stops: chipSays.stops || [], asOf: asOf, loading: !state && !outage, errors: errors }, quiet);
  }

  var host = {
    failed: function (id, why) {
      errors[id] = why;
      // With the panel shut the row cannot say it.
      if (!isOpen()) window.UIFeedback.error(why);
    },
    /* Undo goes with its message, and the keyboard would be left on nothing. */
    refocus: function () {
      var at = document.activeElement;
      if (at !== document.body && !at.closest('#ui-toast-host')) return;
      if (isOpen()) parts.title.focus({ preventScroll: true });
      else if (reachable(chip)) chip.focus({ preventScroll: true });
    }
  };

  /* Watch has its search on the page; elsewhere Watch is where it is. */
  function search() {
    var input = document.querySelector('.watch-search__input');
    onward = true;
    close(false, !input);
    if (input) input.focus();
    else window.location[onEntry() ? 'replace' : 'assign']('/');
  }

  function onClick(e) {
    var target = e.target;
    if (target.closest('.dlp__x') || target === parts.veil) { close(true); return; }
    var row = target.closest('.dlp-row');
    var link = target.closest('a');
    if (link) {
      // Followed, the page goes on without the panel; in another tab it stays.
      if (!e.button && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
        // The panel's history entry is left before the link is followed: under the page it leads
        // to, it would stand in the way of Forward. To where the page already is, nothing follows.
        var here = link.href === window.location.href;
        var entered = onEntry();
        if (here || entered) e.preventDefault();
        close(false);
        if (entered && !here) waiting = link;
      }
      return;
    }
    var button = target.closest('[data-act]');
    if (!button) return;
    var act = button.getAttribute('data-act');
    if (act === 'search') search();
    else if (act === 'reach') {
      // The read that waits for mediaman is made as soon as this finds it.
      if (window.MM.reach.lost()) window.MM.reach.ask(draw);
      else window.MM.downloading.now();
    }
    else if (row && (act === 'cancel' || act === 'look')) {
      var id = row.getAttribute('data-k');
      var item = state.arriving.concat(state.looked).filter(function (one) { return one.id === id; })[0];
      if (item) {
        delete errors[id];
        if (act === 'look') D.look(item, host, (state.chip || {}).stops);
        else D.cancel(item, host);
      }
    }
  }

  function build() {
    parts.veil = el('div', 'dlp__veil');
    parts.title = el('h2', 'dlp__title', 'Downloads', { id: 'dlp-title', tabindex: '-1' });
    parts.rate = el('span', 'dlp__rate');
    var shut = el('button', 'dlp__x', window.MM.dom.icon('i-xmark'), { type: 'button', 'aria-label': 'Close' });
    var head = el('header', 'dlp__head', [el('div', 'dlp__names', [parts.title, parts.rate]), shut]);
    var ul = el('ul', 'dlp__list');
    parts.body = el('div', 'dlp__body', ul);
    parts.grab = el('div', 'dlp__grab profile-handle', null, { 'aria-hidden': 'true' });
    parts.panel = el('section', 'dlp__panel', [parts.grab, head, parts.body]);
    root = el('div', 'dlp', [parts.veil, parts.panel], { id: 'dlp', role: 'dialog', 'aria-labelledby': 'dlp-title' });
    root.inert = true;
    document.body.appendChild(root);
    list = D.list(ul, parts.title);
    // Pulled down by its bar or its title, the sheet shuts, as the Profile sheet does (nav.js).
    if (window.MM.dragShut) {
      drops = [parts.grab, parts.title].map(function (handle) {
        return window.MM.dragShut(handle, parts.panel, isOpen, function () { close(true); });
      });
    }
    root.addEventListener('click', onClick);
    parts.body.addEventListener('scroll', function () { root.classList.toggle('is-scrolled', parts.body.scrollTop > 2); });
  }

  var held = false;

  /* ── Back ── */

  var stoodAt = ''; // the address under the panel's history entry, until that entry has been left
  var going = false; // on the way back off it
  var late = null;
  var waiting = null; // what was pressed meanwhile
  var back = null; // what the panel was opened over, to be told once it has gone
  var onward = false; // it was left for the page's search
  var parsed = document.readyState === 'complete';
  document.addEventListener('DOMContentLoaded', function () { parsed = true; });

  function onEntry() { var s = window.history.state; return !!(s && s.mmDl); }

  function enter() {
    if (onEntry()) return;
    window.history.pushState(Object.assign({}, window.history.state, { mmDl: true }), '');
    stoodAt = window.location.href;
  }

  function leave() {
    if (going) return;
    going = true;
    stoodAt = window.location.href;
    late = window.setTimeout(gone, 1000); // a browser that never answers must not keep the presses
    window.history.back();
  }

  /* *fn* runs once, when the panel has gone from the history as well, with whether it led on to
     the page's search: for what it was opened over. */
  function returnTo(fn) { back = fn; }

  function gone() {
    going = false;
    window.clearTimeout(late);
    var press = waiting;
    waiting = null;
    if (press) press.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    if (isOpen() || onEntry() || !back) return;
    var fn = back;
    back = null;
    fn(onward);
  }

  // Ahead of the page's own listeners: under the panel nothing changed, and they hear nothing.
  window.addEventListener('popstate', function (e) {
    // An entry of the panel's with the panel shut, as after Forward: it is passed over.
    if (onEntry()) {
      gone();
      if (!isOpen()) leave();
      return;
    }
    if (window.location.href === stoodAt) e.stopImmediatePropagation();
    stoodAt = '';
    if (!going) close(false);
    else if (isOpen()) enter(); // opened again before the browser had gone back
    gone();
  }, true);

  // A press that comes before the browser has gone back waits for it: the page it opened would
  // be the one gone back from.
  window.addEventListener('click', function (e) {
    if (!going) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    waiting = e.target.closest('a, button, input, label, summary') || e.target;
  }, true);

  // Loaded again on the panel's entry, which the panel is no longer on.
  window.addEventListener('pageshow', function () { if (!isOpen() && onEntry()) leave(); });

  function open(fromChip, asAdmin, from) {
    if (!root) build();
    if (isOpen()) return;
    onward = false;
    chip = fromChip || null;
    opener = from || null;
    before = document.activeElement;
    if (asAdmin !== undefined) admin = !!asAdmin;
    order = [];
    errors = {};
    root.inert = false;
    // Dragged shut, it was left far below: put back unseen, so that every opening rises alike.
    parts.panel.style.transition = 'none';
    parts.panel.style.transform = '';
    void parts.panel.offsetWidth;
    parts.panel.style.transition = '';
    root.classList.add('is-open');
    window.MM.dom.placed(root);
    draw(true);
    // From the top each time: it keeps its place only while it is read again.
    parts.body.scrollTop = 0;
    if (chip) {
      chip.setAttribute('aria-expanded', 'true');
      // It grows out of the chip.
      var c = chip.getBoundingClientRect();
      parts.panel.style.setProperty('--dlp-from', c.left + c.width / 2 - parts.panel.offsetLeft + 'px');
    }
    var page = document.documentElement;
    page.classList.add('has-dlp');
    solid = page.classList.contains('has-nav-sheet');
    if (phone.matches) {
      held = true;
      window.MM.inertPage.hold(root);
      document.body.style.overflow = 'hidden';
      page.classList.add('has-nav-sheet');
    } else {
      // A menu on a wide screen: Tab stays in it, and the page under it still takes a press.
      window.MM.inertPage.hold(root, function () {
        return Array.prototype.filter.call(document.body.children, function (n) { return n !== root; });
      });
    }
    parts.title.focus({ preventScroll: true });
    // Shown with the page, its own address is not yet settled.
    if (parsed) enter();
    else document.addEventListener('DOMContentLoaded', function () { if (isOpen()) enter(); });
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    drops.forEach(function (letGo) { letGo(); });
    root.classList.remove('is-open');
    root.inert = true;
    window.MM.inertPage.release(root);
    var page = document.documentElement;
    page.classList.remove('has-dlp');
    if (held) {
      held = false;
      document.body.style.overflow = '';
      if (!solid) page.classList.remove('has-nav-sheet');
    }
    if (chip) chip.setAttribute('aria-expanded', 'false');
    var back = returnFocus && [opener, chip, before].filter(reachable)[0];
    if (back) back.focus({ preventScroll: true });
    if (onEntry()) leave();
  }

  document.addEventListener('pointerdown', function (e) {
    if (!isOpen() || covered() || root.contains(e.target) || (chip && chip.contains(e.target))) return;
    // A message's button, its Undo among them, is not a way out.
    if (e.target.closest && e.target.closest('.ui-toast-host')) return;
    close(false);
  }, true);
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || e.defaultPrevented || !isOpen() || covered()) return;
    e.preventDefault();
    e.stopPropagation();
    close(true);
  }, true);
  /* Tab goes round the panel and on to a message's buttons, its Undo among them, which stand
     outside it. With no message up, modal-a11y.js goes round the panel alone. */
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Tab' || e.defaultPrevented || !isOpen() || covered()) return;
    var said = document.querySelectorAll('#ui-toast-host .ui-toast:not(.is-leaving) button');
    if (!said.length) return;
    var stops = Array.prototype.filter.call(root.querySelectorAll('a[href], button:not([disabled])'), reachable)
      .concat(Array.prototype.slice.call(said));
    var at = stops.indexOf(document.activeElement);
    if (e.shiftKey) at = at <= 0 ? stops.length - 1 : at - 1;
    else at = (at + 1) % stops.length;
    e.preventDefault();
    stops[at].focus();
  }, true);
  // Turned, the sheet becomes a menu.
  phone.addEventListener('change', function () { if (isOpen()) close(root.contains(document.activeElement)); });

  D.panel = { open: open, close: close, isOpen: isOpen, returnTo: returnTo };
  if (window.MM.downloading) window.MM.downloading.subscribe(heard);
  window.MM.reach.watch(function () { draw(); });
})();
