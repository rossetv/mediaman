/* A page the sign-in page fades into. The page that moved away opted in, and Chromium logs an
   error and cuts unless this one does too. Opted in only while it arrives: left on, the move off
   it to a page that is not opted in would be the one to log.
   Loaded in <head>, not deferred, so the opt-in is there before the page is first shown.
   A page that is only sometimes arrived at from the sign-in page (Watch) loads it with
   data-on-request and asks with window.mmFadeIn() when it is. */
(function () {
  'use strict';
  var me = window.document.currentScript;

  function optIn() {
    // A browser without the event fades no move between two pages, so has nothing to opt in to.
    if (!('onpagereveal' in window)) return;
    var d = window.document;
    var sheet;
    try {
      sheet = new window.CSSStyleSheet();
      sheet.replaceSync('@view-transition { navigation: auto; }');
      d.adoptedStyleSheets = d.adoptedStyleSheets.concat(sheet);
    } catch (e) { return; /* no sheets made in script: the page cuts in */ }
    // Once a move off the page has begun, the opt-in stays until the page is seen to stay: Chromium
    // readies the move's fade before pageswap, and the opt-in going in between aborts it with an
    // error nobody can catch. The fade into the page ends as that move starts, so the drop would
    // land just there. A move that never comes (a 204, a download, a declined prompt) or a page
    // brought back from the back-forward cache lets it go.
    var STAYED_MS = 2000;
    var due = false;
    var leaving = 0;
    function drop() {
      due = true;
      if (leaving) return;
      window.removeEventListener('beforeunload', leave);
      window.removeEventListener('pageshow', back);
      d.adoptedStyleSheets = d.adoptedStyleSheets.filter(function (s) { return s !== sheet; });
      // Chromium hears the opt-in is gone only as styles are next worked out: worked out now, a
      // move that commits before the next frame is not taken for an opted-in one.
      window.getComputedStyle(d.documentElement).getPropertyValue('opacity');
    }
    function stay() {
      window.clearTimeout(leaving);
      leaving = 0;
      if (due) drop();
    }
    function leave() {
      window.clearTimeout(leaving);
      leaving = window.setTimeout(stay, STAYED_MS);
    }
    function back(e) { if (e.persisted) stay(); }
    window.addEventListener('beforeunload', leave);
    window.addEventListener('pageshow', back);
    window.addEventListener('pagereveal', function (e) {
      if (e.viewTransition) e.viewTransition.finished.then(drop, drop);
      else drop();
    }, { once: true });
    // Left while the fade into it still plays, the page is still opted in, and the move off it to
    // a page that is not would log. The move off it is not this page's to fade, so it cuts.
    window.addEventListener('pageswap', function (e) {
      var t = e.viewTransition;
      if (!t || d.adoptedStyleSheets.indexOf(sheet) === -1) return;
      t.ready.catch(function () { /* skipped on purpose: WebKit would log it as unhandled */ });
      t.skipTransition();
    });
  }

  if (me && me.hasAttribute('data-on-request')) window.mmFadeIn = optIn;
  else optIn();
})();
