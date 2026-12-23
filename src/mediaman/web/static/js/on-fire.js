/* The one banner, for admins: what mediaman cannot get over alone, in a sentence, with the way to
 * where it is mended. The server says which, with what the header's chip asks for (downloading.js);
 * it goes with the first answer that has none. While mediaman does not answer it stays as it was.
 */
(function () {
  'use strict';

  if (!document.querySelector('.dl-chip[data-admin]') || !window.MM.downloading) return;

  var el = window.MM.dom.el;
  var words = el('p', 'on-fire__say');
  var way = el('a', 'on-fire__way', 'Open Settings');
  var bar = el('div', 'on-fire', [window.MM.dom.icon('i-triangle-exclamation'), words, way], { role: 'status' });

  window.MM.downloading.subscribe(function (state) {
    if (state.lost || !state.chip) return;
    var fire = state.chip.fire;
    var there = !!fire && /^\/(?![\/\\])/.test(fire.href);
    if (there && words.textContent !== fire.text) words.textContent = fire.text;
    if (there) way.setAttribute('href', fire.href);
    if (there && !bar.parentNode) document.body.appendChild(bar);
    if (!there && bar.parentNode) bar.remove();
    document.documentElement.classList.toggle('has-fire', there);
  });
})();
