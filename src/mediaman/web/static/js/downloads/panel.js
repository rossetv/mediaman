/* The Downloads panel: one list that grows out of the header's chip, a sheet on a phone. It asks
 * GET /api/downloads only while it is open (and once as the pointer or the keyboard comes to the
 * chip), more often while something moves. Open, it stands on a history entry of its own at the
 * page's address, so that the browser's Back shuts it and stays on the page. On MM.downloads.panel:
 *
 *   open(chip, admin, from)
 *                        it grows out of *chip*, which gets aria-expanded; *admin* titles it before
 *                        the first answer is in; shut by the keyboard, the focus goes back to *from*
 *                        (the link that was pressed) while that shows, else to the chip, else, over a
 *                        sheet that has the chip out of reach, to where it was
 *   close(returnFocus)
 *   isOpen()
 *   prefetch()           read once while shut, so that it opens drawn
 *   returnTo(fn)         told once as the panel has gone, for what it was opened over
 *
 * Needs core/reach.js, api.js and dom.js, downloading.js, modal-a11y.js, nav.js for the drag, and say.js,
 * list.js and act.js beside it.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;

  var ADDRESS = '/api/downloads';
  var HURRY_MS = 2000; // after Look now or Try another copy, for HURRY_FOR_MS at most
  var HURRY_FOR_MS = 60000;
  var BUSY_MS = 5000;
  var IDLE_MS = 30000;
  var FRESH_MS = 5000; // a held answer younger than this is not read again while shut
  var FAIL_MAX_MS = 60000;
  var MOVED_MS = 340; // what a change of the list moves has come to a stop
  // While the engine cannot be asked, the answer lists nothing: what was last drawn stays. A viewer
  // is told "unavailable" for any of these.
  var SILENT = { off: true, starting: true, engine: true, unavailable: true };

  var root = null;
  var parts = {};
  var list = null;
  var chip = null;
  var opener = null;
  var before = null; // what had the keyboard as it opened
  var solid = false; // the bar was solid as it opened, under a sheet
  var drops = []; // what lets go of a drag of the sheet under way
  var admin = false;
  var data = null; // the last answer: {admin, outage, stops, setup, rate, items}
  var readAt = 0;
  var failures = 0;
  var cut = ''; // "signedout", or "unavailable" where mediaman answers but not this: no answer says either
  var timer = null;
  var asking = false;
  var again = false;
  var epoch = 0; // a read that started before a press was answered is out of date
  var hurried = {}; // by item key: {until, look} of a press whose work goes on
  var all = {};
  // lost: whose error is only that the server did not answer; answered: how many copies in doubt of a
  // title were answered for since the panel opened.
  var state = { open: null, pressed: null, busy: {}, errors: {}, lost: {}, answered: {}, plans: {} };

  var phone = window.matchMedia('(max-width: 699.98px)');

  function isOpen() { return !!root && root.classList.contains('is-open'); }
  // A dialog over the panel holds it inert.
  function covered() { return !!root.inert; }

  // Whether the keyboard can be given to *node*, and be seen there.
  function reachable(node) {
    return !!node && node.isConnected && node.getClientRects().length > 0 &&
      getComputedStyle(node).visibility !== 'hidden' && !node.closest('[inert]');
  }

  function moving(item) {
    return item.state === 'downloading' || item.state === 'almost_ready' || item.state === 'waiting_for_space' || !!item.looking;
  }

  function wait() {
    if (failures) return Math.min(BUSY_MS * Math.pow(2, failures - 1), FAIL_MAX_MS);
    var now = Date.now();
    var hurry = Object.keys(hurried).some(function (key) { return hurried[key].until > now; });
    if (hurry) return HURRY_MS;
    return data && data.items.some(moving) ? BUSY_MS : IDLE_MS;
  }

  function schedule() {
    window.clearTimeout(timer);
    timer = null;
    if (!isOpen() || document.hidden || cut === 'signedout') return;
    timer = window.setTimeout(window.MM.api.poll(ask), wait());
  }

  /* A look that a press started has ended with nothing found: say so once. */
  function looked(items) {
    Object.keys(hurried).forEach(function (key) {
      var item = items.filter(function (i) { return i.key === key; })[0];
      // A held one says it is searching only by offering no look.
      var busy = !!item && (!!item.looking || item.state === 'queued' || (item.state === 'needs_attention' && item.can.indexOf('look') < 0));
      if (busy) return;
      if (hurried[key].look && item && (item.state === 'searching' || item.state === 'stuck' || item.state === 'given_up')) {
        window.UIFeedback.toast('Nothing new for ' + item.title + ' yet. It looks again by itself.');
      }
      delete hurried[key];
    });
  }

  function take(answer) {
    if (!answer || !Array.isArray(answer.items)) return false;
    var outage = answer.outage || '';
    var items = SILENT[outage] && !answer.items.length && data ? data.items : answer.items;
    data = { admin: !!answer.admin, outage: outage, stops: answer.stops || [], setup: answer.setup || '', rate: answer.rate || 0, items: items };
    admin = data.admin;
    readAt = Date.now();
    failures = 0;
    cut = '';
    Object.keys(state.lost).forEach(function (key) { if (state.lost[key]) delete state.errors[key]; });
    state.lost = {};
    looked(items);
    draw();
    return true;
  }

  function failed(err) {
    if (err && err.status === 401) cut = 'signedout';
    else {
      failures += 1;
      // One is a hiccup, unless there is nothing yet to show.
      if (failures > 1 || !data) cut = 'unavailable';
    }
    draw();
  }

  function ask() {
    window.clearTimeout(timer);
    timer = null;
    if (asking) { again = true; return Promise.resolve(); }
    asking = true;
    var mine = epoch;
    function over() {
      asking = false;
      var soon = again;
      again = false;
      if (soon) ask();
      else schedule();
    }
    return window.MM.api.get(ADDRESS, { stay: true, hold: true }).then(function (answer) {
      if (mine !== epoch) again = true;
      else if (!take(answer)) failed(null);
      over();
    }, function (err) {
      failed(err);
      over();
    });
  }

  /* *how*: 'mine' where the press only unfolds something (MM.dom.moving). */
  function draw(quiet, how) {
    if (!isOpen()) return;
    var outage = cut === 'signedout' ? cut : window.MM.reach.lost() ? 'unreached' : cut || (data ? data.outage : '');
    var items = D.visible(data ? data.items : []);
    var title = admin ? 'Downloads' : 'Your requests';
    if (parts.title.textContent !== title) parts.title.textContent = title;
    var down = !outage && items.some(function (i) { return i.state === 'downloading'; });
    var rate = admin && down && data.rate > 0 ? window.MM.dom.rate(data.rate) : '';
    if (parts.rate.textContent !== rate) parts.rate.textContent = rate;
    var was = list.stands();
    var still = window.MM.dom.moving(how, parts.body);
    list.draw({
      items: items, admin: admin, outage: outage, stops: data ? data.stops : [], setup: data ? data.setup : '', asOf: readAt,
      loading: !data && !outage, open: state.open, pressed: state.pressed, plans: state.plans, busy: state.busy, errors: state.errors, answered: state.answered, all: all
    }, quiet);
    if (quiet || calm() || list.stands() === was) still();
    else window.setTimeout(still, MOVED_MS);
  }

  var host = {
    state: state,
    redraw: function (how) { draw(false, how); },
    /* *key*: the row whose press this answers. It may stand elsewhere now, and where it was on the
       screen it stays there. */
    take: function (answer, key) {
      var seen = !!key && isOpen() && inView(key);
      epoch += 1;
      // The chip and the home page's cards say what the list says.
      window.MM.downloading.now();
      if (!take(answer)) ask();
      else schedule();
      if (!seen) return;
      window.setTimeout(function () {
        var row = isOpen() && rowOf(key);
        if (row) toView(row);
      }, MOVED_MS);
    },
    reread: function () { ask(); },
    shows: function (key) { return isOpen() && inView(key); },
    say: function (words) { parts.said.textContent = words; },
    hurry: function (key, act) {
      hurried[key] = { until: Date.now() + HURRY_FOR_MS, look: act === 'look' };
      schedule();
    },
    /* Undo goes with its message, and the keyboard would be left on nothing: it goes to the row
       that is back, or with the panel shut to the chip. */
    refocus: function (key) {
      var at = document.activeElement;
      if (at !== document.body && !at.closest('#ui-toast-host')) return;
      if (isOpen()) (parts.body.querySelector('[data-k="' + key + '"] [data-act="fold"]') || parts.title).focus({ preventScroll: true });
      else if (reachable(chip)) chip.focus({ preventScroll: true });
    }
  };

  function reach() {
    // mediaman answers and it is something behind it that is out: a new read says whether it is back.
    if (!window.MM.reach.lost()) { ask(); return; }
    if (state.busy.outage) return;
    state.busy.outage = 'reach';
    draw();
    // The read that waits for mediaman is made as soon as this finds it.
    window.MM.reach.ask(function () {
      delete state.busy.outage;
      draw();
    });
  }

  /* Watch has its search on the page; elsewhere Watch is where it is. */
  function search() {
    var input = document.querySelector('.watch-search__input');
    onward = true;
    close(false, !input);
    if (input) input.focus();
    else window.location[onEntry() ? 'replace' : 'assign']('/');
  }

  function calm() { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }

  function rowOf(key) { return parts.body.querySelector('[data-k="' + key + '"]'); }

  function inView(key) {
    var row = rowOf(key);
    var r = row && row.getBoundingClientRect();
    var b = parts.body.getBoundingClientRect();
    return !!r && r.bottom > b.top && r.top < b.bottom;
  }

  function toView(row, how) {
    var still = window.MM.dom.moving(how, parts.body);
    row.scrollIntoView({ block: 'nearest', behavior: calm() ? 'auto' : 'smooth' });
    if (calm()) still();
    else window.setTimeout(still, MOVED_MS);
  }

  function fold(row, key) {
    state.open = state.open === key ? null : key;
    delete state.plans[key];
    draw(false, 'mine');
    if (state.open !== key) return;
    // Once it has unfolded.
    window.setTimeout(function () {
      if (row.isConnected) toView(row, 'mine');
    }, 240);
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
    if (act === 'more') {
      var group = button.getAttribute('data-g');
      all[group] = !all[group];
      if (!all[group]) state.pressed = null;
      draw(false, 'mine');
      if (group === 'back' && all.back) parts.body.scrollTo({ top: parts.body.scrollHeight, behavior: calm() ? 'auto' : 'smooth' });
    } else if (act === 'search') search();
    else if (act === 'reach') reach();
    else if (row) {
      var item = data.items.filter(function (i) { return i.key === row.getAttribute('data-k'); })[0];
      if (!item) return;
      if (act === 'fold') fold(row, item.key);
      else D.press(act, item, host);
    }
  }

  function build() {
    parts.veil = el('div', 'dlp__veil');
    parts.title = el('h2', 'dlp__title', '', { id: 'dlp-title', tabindex: '-1' });
    parts.rate = el('span', 'dlp__rate');
    var shut = el('button', 'dlp__x', window.MM.dom.icon('i-xmark'), { type: 'button', 'aria-label': 'Close' });
    var head = el('header', 'dlp__head', [el('div', 'dlp__names', [parts.title, parts.rate]), shut]);
    var ul = el('ul', 'dlp__list');
    parts.body = el('div', 'dlp__body', ul);
    parts.grab = el('div', 'dlp__grab profile-handle', null, { 'aria-hidden': 'true' });
    parts.panel = el('section', 'dlp__panel', [parts.grab, head, parts.body]);
    parts.said = el('p', 'sr-only', null, { role: 'status' });
    root = el('div', 'dlp', [parts.veil, parts.panel, parts.said], { id: 'dlp', role: 'dialog', 'aria-labelledby': 'dlp-title' });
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
    if (!data && asAdmin !== undefined) admin = !!asAdmin;
    all = {};
    state.open = null;
    state.pressed = null;
    state.errors = {};
    state.lost = {};
    state.answered = {};
    state.plans = {};
    parts.said.textContent = '';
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
    ask();
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    drops.forEach(function (letGo) { letGo(); });
    root.classList.remove('is-open');
    root.inert = true;
    window.clearTimeout(timer);
    timer = null;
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

  function prefetch() {
    if (isOpen() || asking || (data && Date.now() - readAt < FRESH_MS)) return;
    ask();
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
  window.MM.reach.watch(function () { draw(); });
  // Something was pressed elsewhere on the page.
  document.addEventListener('mediaman:poll:now', function (e) {
    if (isOpen() && (e.detail || {}).by !== 'panel') ask();
  });
  document.addEventListener('visibilitychange', function () {
    if (!isOpen()) return;
    if (document.hidden) schedule();
    else ask();
  });
  // Turned, the sheet becomes a menu.
  phone.addEventListener('change', function () { if (isOpen()) close(root.contains(document.activeElement)); });

  D.panel = { open: open, close: close, isOpen: isOpen, prefetch: prefetch, returnTo: returnTo };
})();
