/* MM.panel.letter: a whole mail document drawn inside the page, to look at. A frame is not
   possible, so it goes in a shadow root, which keeps its rules to itself, with its <style> blocks
   adopted as a sheet, as the page's security header lets no <style> element in.

   draw(host, html)   host: an element of the page; html: the mail document. In a button the
                      mail is a picture of itself, and inert; anywhere else it can be read, its
                      links without an address so that a press goes nowhere.
   fit(host)          the mail's own width scaled down into the box that holds host */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var WIDTH = 544; // the mail's card and its own margin
  var NARROW = '(max-width: 520px)'; // where the mail lays itself out for a phone

  function fit(host) {
    var room = host.parentNode.clientWidth;
    if (!room) return;
    var narrow = window.matchMedia(NARROW).matches;
    host.style.width = narrow ? '' : WIDTH + 'px';
    host.style.zoom = narrow ? '' : String(Math.min(1, room / WIDTH));
  }

  function draw(host, html) {
    var mail = new window.DOMParser().parseFromString(html, 'text/html');
    var css = Array.prototype.map.call(mail.querySelectorAll('style'), function (s) { return s.textContent; }).join('\n');
    var body = D.createElement('div');
    body.className = mail.body.className;
    body.setAttribute('style', mail.body.getAttribute('style') || '');
    Array.prototype.forEach.call(mail.body.childNodes, function (node) {
      if (node.nodeName !== 'STYLE' && node.nodeName !== 'SCRIPT') body.appendChild(D.importNode(node, true));
    });
    var sheet = new window.CSSStyleSheet();
    sheet.replaceSync(':host{all:initial;display:block}\n' + css);
    var picture = !!host.closest('button');
    if (!picture) {
      Array.prototype.forEach.call(body.querySelectorAll('a[href]'), function (a) { a.removeAttribute('href'); });
    }
    var root = host.shadowRoot || host.attachShadow({ mode: 'open' });
    root.adoptedStyleSheets = [sheet];
    root.replaceChildren(body);
    host.inert = picture;
    fit(host);
    if (window.ResizeObserver && !host.mmWatched) {
      host.mmWatched = new window.ResizeObserver(function () { fit(host); });
      host.mmWatched.observe(host.parentNode);
    }
  }

  MM.panel = MM.panel || {};
  MM.panel.letter = { draw: draw, fit: fit };
})();
