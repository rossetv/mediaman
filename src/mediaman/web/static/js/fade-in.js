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
    // Once a move off the page has begun, the opt-in stays: Chromium readies the move's fade before
    // pageswap, and the opt-in going in between aborts it with an error nobody can catch. The fade
    // into the page ends as that move starts, so the drop would land just there.
    var leaving = false;
    function leave() { leaving = true; }
    window.addEventListener('beforeunload', leave);
    function drop() {
      window.removeEventListener('beforeunload', leave);
      if (leaving) return;
      d.adoptedStyleSheets = d.adoptedStyleSheets.filter(function (s) { return s !== sheet; });
    }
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
