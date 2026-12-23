/**
 * settings/rows.js — list rows and inline panels that come and go in place.
 *
 * Responsibilities:
 *   - Fade a new row in (`enter`)
 *   - Collapse a removed row out, then move focus that was on it to the
 *     same control on the next row, the previous row, or a fallback (`leave`)
 *   - Fold an inline form or panel (`.setg-fold`) open and shut (`open`,
 *     `close`, `isOpen`), or open and into view (`openInView`)
 *   - Bring a form's status into view (`reveal`), for a late answer only
 *     where the reader still is (`stillAt`)
 *   - Say a size in bytes as the server does (`bytes`)
 *   - Make a list's or a field's line of words, an error or not, with a
 *     Try again button where a load failed (`note`)
 *
 * Cross-module dependencies:
 *   MM.dom  (core/dom.js)
 *
 * Exposes:
 *   MM.settings.rows.enter(row)
 *   MM.settings.rows.leave(row, { focusSelector, fallback, done })
 *   MM.settings.rows.open(panel, done)
 *   MM.settings.rows.openInView(panel)
 *   MM.settings.rows.close(panel, done)
 *   MM.settings.rows.isOpen(panel)
 *   MM.settings.rows.holdFocus(btn, within)
 *   MM.settings.rows.inView(el)
 *   MM.settings.rows.bringIntoView(el)
 *   MM.settings.rows.reveal(status)
 *   MM.settings.rows.stillAt(status, scope)
 *   MM.settings.rows.note(text, tone, retry)
 *   MM.settings.rows.bytes(n)  — "1.2 TB": one decimal below 100, none above
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  function reducedMotion() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  function enter(row) {
    if (reducedMotion()) return;
    row.classList.add('is-entering');
    row.addEventListener('animationend', function () { row.classList.remove('is-entering'); }, { once: true });
  }

  function leave(row, opts) {
    opts = opts || {};
    var hadFocus = MM.dom.focusStillIn(row);
    var sel = opts.focusSelector;
    var next = row.nextElementSibling, prev = row.previousElementSibling;
    var target = (sel && next && next.querySelector(sel)) ||
                 (sel && prev && prev.querySelector(sel)) ||
                 opts.fallback || null;

    var still = MM.dom.moving();
    var finished = false;
    function finish() {
      if (finished) return;
      finished = true;
      row.remove();
      still();
      if (opts.done) opts.done();
      if (hadFocus && target && document.body.contains(target)) target.focus({ preventScroll: true });
    }

    if (reducedMotion()) { finish(); return; }
    // A fixed height first, so the collapse to zero can transition.
    row.style.height = row.offsetHeight + 'px';
    void row.offsetHeight;
    row.classList.add('is-leaving');
    row.style.height = '0px';
    // The opacity fade ends first; the row is gone only when the height has closed.
    row.addEventListener('transitionend', function (e) {
      if (e.target === row && e.propertyName === 'height') finish();
    });
    // transitionend never fires when the row is hidden or the transition is cut short.
    setTimeout(finish, 400);
  }

  // A panel folds through its `is-shut` class and is hidden once shut. Each
  // open or close supersedes the one before, so a panel reopened mid-close
  // stays open and the earlier close never finishes.
  function isOpen(panel) {
    return !panel.hidden && !panel.classList.contains('is-shut');
  }

  function settle(panel, then) {
    var token = panel._foldToken = (panel._foldToken || 0) + 1;
    var settled = false;
    function onEnd(e) { if (e.target === panel && e.propertyName === 'grid-template-rows') finish(); }
    function finish() {
      if (settled) return;
      settled = true;
      panel.removeEventListener('transitionend', onEnd);
      if (panel._foldToken === token) then();
    }
    if (reducedMotion()) { finish(); return; }
    panel.addEventListener('transitionend', onEnd);
    setTimeout(finish, 400);
  }

  function rest(panel) { panel.classList.remove('is-moving'); }

  function unfold(panel, then) {
    if (panel.hidden) {
      panel.classList.add('is-shut');
      panel.hidden = false;
      void panel.offsetHeight;
    }
    panel.classList.add('is-moving');
    panel.classList.remove('is-shut');
    settle(panel, then);
  }

  function open(panel, done) {
    unfold(panel, function () {
      rest(panel);
      if (done) done();
    });
  }

  function bringIntoView(el) {
    el.scrollIntoView({ block: 'nearest', behavior: reducedMotion() ? 'auto' : 'smooth' });
  }

  // Three frames without a move, or about a second and a half at most.
  function whenStill(within, then) {
    if (reducedMotion()) { then(); return; }
    var box = within.closest('.stx__body');
    function at() { return box ? box.scrollTop : window.scrollY; }
    var last = at(), quiet = 0, frames = 0;
    (function look() {
      requestAnimationFrame(function () {
        quiet = at() === last ? quiet + 1 : 0;
        last = at();
        if (quiet >= 3 || ++frames >= 90) then(); else look();
      });
    })();
  }

  // A panel has its height only once it has unfolded. It rests only once the page is still:
  // Safari lays a resting panel's fields out anew and jumps to a focused one it finds off
  // screen, which cuts the smooth scroll short.
  function openInView(panel) {
    unfold(panel, function () {
      var token = panel._foldToken;
      bringIntoView(panel);
      whenStill(panel, function () { if (panel._foldToken === token) rest(panel); });
    });
  }

  // On a phone a status sits under its buttons, where the bottom bar may cover it.
  function reveal(status) { status.scrollIntoView({ block: 'nearest' }); }

  function inView(el) { return MM.dom.inView(el); }
  function stillAt(status, scope) { return MM.dom.stillAt(status, scope); }

  function close(panel, done) {
    done = done || function () {};
    if (panel.hidden) { done(); return; }
    panel.classList.add('is-moving', 'is-shut');
    settle(panel, function () {
      rest(panel);
      panel.hidden = true;
      panel.classList.remove('is-shut');
      done();
    });
  }

  // Safari focuses no button that is clicked, and a dialog returns the focus to what had it.
  function holdFocus(btn, within) {
    if (!(within || btn).contains(document.activeElement)) btn.focus({ preventScroll: true });
  }

  // A line of words in a list or under a field. An error is marked by its class, which forced
  // colours draw as a bar where they drop the red. With *retry* (which returns a promise) a
  // Try again button follows; once what it loaded has replaced the line, the focus it had stays
  // in the list.
  function note(text, tone, retry) {
    var el = document.createElement('div');
    el.className = tone === 'err' ? 'fld-sub is-err' : 'fld-sub';
    el.textContent = text;
    if (!retry) return el;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'setg-retry';
    btn.textContent = 'Try again';
    btn.addEventListener('click', function () {
      if (btn.getAttribute('aria-disabled') === 'true') return;
      var list = el.parentNode;
      holdFocus(btn);
      btn.setAttribute('aria-disabled', 'true');
      btn.textContent = 'Trying…';
      Promise.resolve(retry()).then(function () {
        if (document.body.contains(btn)) {
          btn.removeAttribute('aria-disabled');
          btn.textContent = 'Try again';
          return;
        }
        var lost = document.activeElement;
        if (!list || (lost && lost !== btn && lost !== document.body)) return;
        var again = list.querySelector('.setg-retry');
        if (!again) list.tabIndex = -1;
        (again || list).focus({ preventScroll: true });
      });
    });
    el.appendChild(document.createTextNode(' '));
    el.appendChild(btn);
    return el;
  }

  function bytes(n) {
    var units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    if (!(n > 0)) return '0 B';
    var i = 0;
    while (n >= Math.pow(1024, i + 1) && i < units.length - 1) i++;
    if (!i) return n + ' B';
    function onePlace(v) { return (v < 100 ? v.toFixed(1) : v.toFixed(0)).replace(/\.0$/, ''); }
    var text = onePlace(n / Math.pow(1024, i));
    // A value that rounds to 1024 of a unit is said in the next one.
    if (parseFloat(text) >= 1024 && i < units.length - 1) text = onePlace(n / Math.pow(1024, ++i));
    return text + ' ' + units[i];
  }

  MM.settings.rows = {
    enter: enter, leave: leave, open: open, openInView: openInView, close: close, isOpen: isOpen,
    holdFocus: holdFocus, inView: inView, bringIntoView: bringIntoView, reveal: reveal, stillAt: stillAt,
    note: note, bytes: bytes,
  };
})();
