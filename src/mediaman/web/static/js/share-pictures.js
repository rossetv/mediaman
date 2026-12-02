/* A shared page's hero: the poster and its blurred copy fade in once loaded (_share.css), not in
   one frame over what stood there. One loaded before this ran is shown as it is; the rest are held
   hidden here, so that without this script they simply show. The wide picture is
   broken-poster.js's to show. */
(function () {
  'use strict';

  var pictures = document.querySelectorAll('.share-hero > .watch-banner__bg--fill, .share-hero > .watch-banner__poster');
  Array.prototype.forEach.call(pictures, function (img) {
    if (img.complete && img.naturalWidth) {
      img.setAttribute('data-shown', 'at-once');
      return;
    }
    img.setAttribute('data-shown', 'waiting');
    img.addEventListener('load', function () { img.setAttribute('data-shown', ''); });
  });
})();
