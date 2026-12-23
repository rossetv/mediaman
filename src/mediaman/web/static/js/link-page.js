/* A mail link's page (_link.html): a press is sent without leaving the page, and what the server
   answers with is drawn into it, so the one pill changes in place. With no script the form posts
   itself and the answer is a page of its own.

   Where no answer comes, or one that is no such page, nobody knows whether the press went through:
   the page is read again, and says so only when it still offers the same press. */
(function () {
  'use strict';

  var ANSWER_MS = 15000;
  var FAILED = 'That didn’t go through. Nothing has changed.';
  var SILENT = 'mediaman didn’t answer. Try again in a moment.';

  var page = document.querySelector('[data-link-page]');
  if (!page) return;

  /* The page *request* answers with; rejects where it is another or none. */
  function read(url, request) {
    var stop = new AbortController();
    var timer = setTimeout(function () { stop.abort(); }, ANSWER_MS);
    request.signal = stop.signal;
    request.credentials = 'same-origin';
    request.headers = { Accept: 'text/html' };
    return fetch(url, request).then(function (answer) { return answer.text(); }).then(function (html) {
      var told = new DOMParser().parseFromString(html, 'text/html');
      if (!told.querySelector('[data-link-page]')) throw new Error('not a link page');
      return told;
    }).finally(function () { clearTimeout(timer); });
  }

  function draw(told) {
    var parts = told.querySelectorAll('[data-part]');
    page.querySelectorAll('[data-part]').forEach(function (part, i) {
      part.replaceChildren.apply(part, Array.from(parts[i].childNodes).map(function (node) { return document.importNode(node, true); }));
    });
    page.querySelectorAll('[data-again]').forEach(function (link) { link.hidden = false; });
    /* The answer came when it came: a finger still tapping presses nothing it brought. */
    window.MM.dom.placed(page);
    document.title = told.title;
    page.classList.remove('is-new');
    void page.offsetWidth; // so that a second change comes in as the first did
    page.classList.add('is-new');
    /* What was pressed is gone, and the keyboard's place with it. */
    page.querySelector('.share-pill').focus({ preventScroll: true });
  }

  function busy(form, on) {
    var button = form.querySelector('[data-busy]');
    var words = button.querySelector('.share-pill__in') || button;
    if (!on) {
      button.removeAttribute('aria-disabled');
      words.textContent = 'Try again';
      return;
    }
    /* Not the disabled attribute: that would drop the keyboard's focus. */
    button.setAttribute('aria-disabled', 'true');
    var spin = document.createElement('span');
    spin.className = 'btn-spinner';
    spin.setAttribute('aria-hidden', 'true');
    words.replaceChildren(spin, button.getAttribute('data-busy'));
  }

  function say(words) { page.querySelector('.link-page__text').textContent = words; }

  /* The press of *form*, where the page drawn offers it too. */
  function samePress(form) {
    function what(f) { return f.action + ' ' + new FormData(f).get('do'); }
    return Array.from(page.querySelectorAll('[data-link-form]')).find(function (f) { return what(f) === what(form); });
  }

  page.addEventListener('submit', function (e) {
    var form = e.target;
    if (!form.matches('[data-link-form]')) return;
    e.preventDefault();
    if (form.querySelector('[aria-disabled]')) return;
    var body = new URLSearchParams(new FormData(form));
    busy(form, true);
    read(form.action, { method: 'POST', body: body }).then(draw, function () {
      return read(window.location.href, { cache: 'no-store' }).then(function (told) {
        draw(told);
        var again = samePress(form);
        if (!again) return;
        say(FAILED);
        busy(again, false);
      }, function () {
        say(SILENT);
        busy(form, false);
      });
    });
  });
})();
