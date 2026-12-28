/**
 * settings/rows.js — list rows and inline panels that go and fold in place.
 *
 * Responsibilities:
 *   - Collapse a removed row out, then move focus that was on it to the
 *     same control on the next row, the previous row, or a fallback (`leave`)
 *   - Fold an inline panel (`.setg-fold`) open and shut (`open`, `close`)
 *
 * Cross-module dependencies:
 *   MM.dom  (core/dom.js)
 *
 * Exposes:
 *   MM.settings.rows.leave(row, { focusSelector, fallback, done })
 *   MM.settings.rows.open(panel, done)
 *   MM.settings.rows.close(panel, done)
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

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

    if (MM.dom.reducedMotion()) { finish(); return; }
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
    if (MM.dom.reducedMotion()) { finish(); return; }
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

  MM.settings.rows = { leave: leave, open: open, close: close };
})();
