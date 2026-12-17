/* A page the sign-in page fades into. The page that moved away opted in, and Chromium logs an
   error and cuts unless this one does too. Opted in only while it arrives: left on, the move off
   it to a page that is not opted in would be the one to log.
   Loaded in <head>, not deferred, so the opt-in is there before the page is first shown. */
(function () {
  'use strict';
  // A browser without the event fades no move between two pages, so has nothing to opt in to.
  if (!('onpagereveal' in window)) return;
  try {
    var sheet = new window.CSSStyleSheet();
    sheet.replaceSync('@view-transition { navigation: auto; }');
    var d = window.document;
    d.adoptedStyleSheets = d.adoptedStyleSheets.concat(sheet);
  } catch (e) { return; /* no sheets made in script: the page cuts in */ }
  function drop() {
    d.adoptedStyleSheets = d.adoptedStyleSheets.filter(function (s) { return s !== sheet; });
  }
  window.addEventListener('pagereveal', function (e) {
    if (e.viewTransition) e.viewTransition.finished.then(drop, drop);
    else drop();
  }, { once: true });
})();
