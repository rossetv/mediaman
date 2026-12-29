/**
 * panel/offline.js — while mediaman is not answering, nothing can be changed. A line at the top of
 * the panel says so, with the time of what is shown and a way to ask again, and everything with
 * `data-changes`, wherever it stands and whenever it is drawn, is out of use: still reached with
 * Tab, but its click, Enter, Space, change and submit go no further, and a choice, number (a
 * `.dl-num` limit too) or time changed all the same shows what it showed before. Once mediaman
 * answers, the page on show is read again and all of it goes. A control that was at rest already
 * stays so.
 *
 * Needs core/reach.js, core/dom.js, panel/parts.js and watch/you.js.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var CHANGES = '[data-changes]';
  var line = null; // the line on show; while it is up, everything rests
  var observer = null;

  function changing(node) { return !!(node && node.closest && node.closest(CHANGES)); }

  function rest(node) {
    // What is at rest for another reason is not marked, so it is not taken back.
    if (node.getAttribute('aria-disabled') !== 'true') {
      node.setAttribute('aria-disabled', 'true');
      node.setAttribute('data-offline', '');
    }
    // aria-disabled stops no typing.
    if (/^(INPUT|TEXTAREA)$/.test(node.tagName) && !node.readOnly) {
      node.readOnly = true;
      node.setAttribute('data-offline-typing', '');
    }
  }

  function sweep() { MM.dom.qa(CHANGES).forEach(rest); }

  function wake() {
    MM.dom.qa('[data-offline]').forEach(function (node) {
      node.removeAttribute('aria-disabled');
      node.removeAttribute('data-offline');
    });
    MM.dom.qa('[data-offline-typing]').forEach(function (node) {
      node.readOnly = false;
      node.removeAttribute('data-offline-typing');
    });
  }

  function stop(e) {
    e.preventDefault();
    e.stopImmediatePropagation();
  }

  // What saves as it is changed, so what it shows must be what is saved. Words typed are left.
  var AT_ONCE = 'select, input[type="number"], input[type="time"], input[type="date"], input.dl-num';
  var shown = new WeakMap(); // each one's value before the change now made

  function keep(node) { if (node.matches && node.matches(AT_ONCE)) shown.set(node, node.value); }

  window.addEventListener('focusin', function (e) { keep(e.target); }, true);

  // Ahead of every listener of a page's, on the way down.
  ['click', 'change', 'keydown', 'submit'].forEach(function (type) {
    window.addEventListener(type, function (e) {
      if (!line) {
        if (type === 'change') keep(e.target);
        return;
      }
      if (type === 'keydown' && e.key !== 'Enter' && e.key !== ' ') return;
      if (type === 'submit') {
        var form = e.target;
        if (changing(e.submitter) || changing(form) || form.querySelector('[type="submit"][data-changes]')) stop(e);
      } else if (changing(e.target)) {
        stop(e);
        if (type === 'change' && shown.has(e.target)) {
          e.target.value = shown.get(e.target);
          // Nothing typed is left, so the page may draw it anew.
          e.target.removeAttribute('data-typed');
        }
      }
    }, true);
  });

  function clock(at) {
    var d = new Date(at);
    return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
  }

  function ask(button) {
    var done = MM.parts.wait(button, 'Trying…');
    MM.reach.ask(function () { done(); }, true);
  }

  // A browser that is offline says that instead: then it is not mediaman that is silent.
  function says() {
    return window.navigator.onLine === false ? MM.reach.words().title : 'mediaman isn’t answering';
  }

  function lose() {
    var views = D.querySelector('#you .you__views');
    if (!views) return;
    var title = says();
    if (line) {
      // Gone offline, or back online, while it is up.
      MM.dom.q('b', line).textContent = title;
      return;
    }
    line = MM.parts.note({
      tone: 'line',
      title: title,
      text: 'Everything here is as it was at ' + clock(MM.reach.began()) + '.',
      action: { label: 'Try again', onPress: ask }
    });
    views.parentNode.insertBefore(line, views);
    sweep();
    observer = new MutationObserver(sweep);
    observer.observe(D.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-changes', 'aria-disabled'] });
    // Told of the answer itself: after a sleep, lost() is off before one has come.
    MM.reach.when(found, true, true);
  }

  function found() {
    MM.you.reread();
    observer.disconnect();
    line.remove();
    line = null;
    wake();
  }

  MM.reach.watch(function () { if (MM.reach.lost()) lose(); });
})();
