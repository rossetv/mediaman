/* The page the sign-in page fades into. The page that moved away opted in, and Chromium logs an
   error and cuts unless this one does too. Opted in only while it arrives: left on, the move off
   it to a page that is not opted in would be the one to log. */
(function () {
  'use strict';
  try {
    var sheet = new window.CSSStyleSheet();
    sheet.replaceSync('@view-transition { navigation: auto; }');
    var d = window.document;
    d.adoptedStyleSheets = d.adoptedStyleSheets.concat(sheet);
    window.addEventListener('load', function () {
      window.setTimeout(function () {
        d.adoptedStyleSheets = d.adoptedStyleSheets.filter(function (s) { return s !== sheet; });
      }, 600);
    });
  } catch (e) { /* no sheets made in script: the page cuts in */ }
})();
