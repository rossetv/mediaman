/* eslint-disable no-var */
/*
 * Delegated handler that sets ``data-broken`` on a poster ``<img>`` that fails
 * to load.  The CSP drops ``'unsafe-inline'`` from ``script-src``, so an inline
 * ``onerror=`` attribute would not fire.
 *
 * Markup contract: any ``<img>`` that should opt into the
 * "data-broken when load fails" CSS treatment must carry a
 * ``data-broken-on-error`` attribute.  CSS keys off
 * ``img[data-broken]`` for the fallback styling, so the rule below
 * stamps the same ``dataset.broken=""`` flag the inline handler used
 * to set.
 */
(function () {
  'use strict';

  // An ``<img data-wide-art>`` fills a wide hero. One too square or too small
  // to do that is marked as if it had failed, so the hero shows its stand-in.
  // One that fits carries ``data-fit``: ``at-once`` when it had loaded before
  // this script ran, so a page that held it back until now need not fade it in.
  var MIN_ART_RATIO = 1.4;
  var MIN_ART_WIDTH = 700;

  // With a width-based srcset the browser reports the picture in CSS pixels, so its real width is
  // that scaled by the chosen candidate's width over the width it is drawn at (the screen's, if unseen).
  function pixelWidth(img) {
    var chosen = /[?&]w=([0-9]+)/.exec(img.currentSrc || '');
    var drawn = (img.getBoundingClientRect && img.getBoundingClientRect().width) || innerWidth;
    return img.hasAttribute('sizes') && chosen && drawn ? img.naturalWidth * chosen[1] / drawn : img.naturalWidth;
  }

  function unfit(img) {
    return pixelWidth(img) < MIN_ART_WIDTH || img.naturalWidth < MIN_ART_RATIO * img.naturalHeight;
  }

  // A srcset is drawn over src, so an address set by hand replaces it, not clears it: with none
  // left for a moment, the old src would be fetched.
  function setSrc(img, src) {
    if (img.hasAttribute('srcset')) {
      img.srcset = src;
      img.removeAttribute('sizes');
    }
    img.src = src;
  }

  // ``data-next-src`` names one more picture to try before the mark. The image
  // carries ``data-retrying`` until that one has loaded or failed too.
  function fail(img) {
    delete img.dataset.fit;
    var next = img.dataset.nextSrc;
    if (next) {
      delete img.dataset.nextSrc;
      img.dataset.retrying = '';
      setSrc(img, next);
      if (img.hasAttribute('data-wide-art') && img.parentNode) follow(img.parentNode, next);
      return;
    }
    delete img.dataset.retrying;
    img.dataset.broken = '';
    var box = tintedBox(img);
    if (box) box.setAttribute('data-noart', '');
  }

  // A card's poster box draws its own stand-in once told it has no picture.
  function tintedBox(img) {
    var box = img.parentNode;
    if (box && box.tagName === 'PICTURE') box = box.parentNode;
    return box && box.hasAttribute && box.hasAttribute('data-tint') ? box : null;
  }

  // A banner's blurred copy of its picture goes on to the next picture with it: a first
  // picture too narrow to show still loads, so the copy alone would keep it.
  function follow(banner, src) {
    [].slice.call(banner.querySelectorAll('.mm-bg-blur')).forEach(function (copy) {
      if (copy.getAttribute('src') === src) return;
      delete copy.dataset.nextSrc;
      delete copy.dataset.broken;
      setSrc(copy, src);
    });
  }

  // These routes fail where they are asked too much at once or their source is slow,
  // so the same address may well answer a little later. What one refuses it goes on
  // refusing for a minute, so the last try comes after that; one between comes while a
  // person still waits on the page.
  var OWN_ROUTES = ['/api/watch/img/', '/api/watch/thumb/'];
  var RETRY_MS = [3000, 20000, 65000];
  // Pictures that failed together are asked for again a few at a time.
  var ABREAST = 4;
  var APART_MS = 500;
  var queue = [];
  var asking = 0;
  var tried = new WeakMap(); // image -> { src, times, pending }
  // The mark of a picture that came back, while its stand-in still shows.
  var COMING = 'coming';

  function failedToLoad(img) {
    var src = img.getAttribute('src') || '';
    var again = !img.dataset.nextSrc && OWN_ROUTES.some(function (route) { return src.indexOf(route) === 0; });
    fail(img);
    if (!again) { tried.delete(img); return; }
    var state = tried.get(img);
    if (!state || state.src !== src) {
      state = { src: src, times: 0, pending: false };
      tried.set(img, state);
    }
    if (!state.pending) retry(img, state);
  }

  /* Asks for it behind the stand-in, and puts it in where it came and is still wanted. */
  function retry(img, state) {
    if (state.times >= RETRY_MS.length) return;
    state.pending = true;
    setTimeout(function () {
      queue.push([img, state]);
      askNext();
    }, RETRY_MS[state.times]);
  }

  // One the person can see goes before those further on.
  function askNext() {
    while (asking < ABREAST && queue.length) {
      var at = queue.findIndex(function (entry) { return inView(entry[0]); });
      ask.apply(null, queue.splice(Math.max(at, 0), 1)[0]);
    }
  }

  // A marked picture is not drawn, so where it stands is where its stand-in is.
  function inView(img) {
    var box = img.parentNode && img.parentNode.getBoundingClientRect ? img.parentNode.getBoundingClientRect() : null;
    return !!box && box.bottom > 0 && box.right > 0 && box.top < innerHeight && box.left < innerWidth;
  }

  function wanted(img, state) {
    if (tried.get(img) !== state) return false;
    if (img.dataset.broken === '' && img.isConnected && !img.hidden && img.getAttribute('src') === state.src) return true;
    tried.delete(img);
    return false;
  }

  function ask(img, state) {
    if (!wanted(img, state)) return;
    state.times += 1;
    asking += 1;
    var probe = new Image();
    function answered() {
      state.pending = false;
      setTimeout(function () { asking -= 1; askNext(); }, APART_MS);
    }
    probe.onload = function () {
      answered();
      if (!wanted(img, state)) return;
      img.dataset.broken = COMING;
      img.decoding = 'sync'; // or it can be drawn empty for a frame
      // Safari keeps the failure for an address set where it already stands.
      img.removeAttribute('src');
      setSrc(img, state.src);
    };
    probe.onerror = function () {
      answered();
      retry(img, state);
    };
    probe.src = state.src;
  }

  function settle(img) {
    if (img.dataset.broken !== COMING) return;
    delete img.dataset.broken;
    var box = tintedBox(img);
    if (box) box.removeAttribute('data-noart');
  }

  /* Fades the picture in over its stand-in, or a banner's stand-ins, which lie over it, out. */
  function fadeIn(img) {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
      // Once drawn whole, so no transition of its own can start from nothing as its stand-in goes.
      requestAnimationFrame(function () { settle(img); });
      return;
    }
    var style = getComputedStyle(document.documentElement);
    var over = img.hasAttribute('data-wide-art')
      ? [].slice.call(img.parentNode.querySelectorAll('.watch-banner__bg--fill:not([data-broken]), .watch-banner__poster:not([data-broken])'))
      : [];
    var frames = over.length ? [{}, { opacity: 0 }] : [{ opacity: 0 }, {}];
    (over.length ? over : [img]).forEach(function (part) {
      part.animate(frames, {
        duration: parseFloat(style.getPropertyValue('--dur')) * 1000 || 200,
        easing: style.getPropertyValue('--ease-out').trim() || 'ease-out',
      }).onfinish = function () { settle(img); };
    });
  }

  function judge(img, fit) {
    if (unfit(img)) {
      fail(img);
      return;
    }
    delete img.dataset.retrying;
    img.dataset.fit = fit;
  }

  document.addEventListener(
    'load',
    function (event) {
      var target = event.target;
      if (!target || target.tagName !== 'IMG') return;
      tried.delete(target);
      if (target.hasAttribute('data-wide-art')) {
        // A picture judged below can still have its load event to come.
        judge(target, target.dataset.fit || '');
      } else if (target.dataset.broken === '' && target.naturalWidth) {
        // Marked, then given another address that came: a larger photo for one refused.
        target.dataset.broken = COMING;
      }
      if (target.dataset.broken === COMING) fadeIn(target);
    },
    true,
  );

  // ``error`` events do not bubble in the DOM tree the way other
  // events do, but the ``capture`` phase still works on ``document``,
  // so a single delegated listener at document scope catches every
  // image-load failure.
  document.addEventListener(
    'error',
    function (event) {
      var target = event.target;
      if (
        target &&
        target.tagName === 'IMG' &&
        target.hasAttribute('data-broken-on-error')
      ) {
        failedToLoad(target);
      }
    },
    true,
  );

  // An image that failed before this deferred script ran, or before its card was
  // on the page, fired its event unseen; it is marked now, or as it arrives.
  function markFailed(root) {
    if (!root.querySelectorAll) return;
    var found = [].slice.call(root.querySelectorAll('img[data-broken-on-error]'));
    if (root.matches && root.matches('img[data-broken-on-error]')) found.push(root);
    for (var i = 0; i < found.length; i++) {
      var img = found[i];
      if (img.complete && img.naturalWidth === 0 && img.getAttribute('src') && !('broken' in img.dataset)) {
        failedToLoad(img);
      }
    }
  }
  markFailed(document);
  new MutationObserver(function (changes) {
    changes.forEach(function (change) { Array.prototype.forEach.call(change.addedNodes, markFailed); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  var wide = document.querySelectorAll('img[data-wide-art]');
  for (var j = 0; j < wide.length; j++) {
    if (wide[j].complete && wide[j].naturalWidth) judge(wide[j], 'at-once');
  }
})();
