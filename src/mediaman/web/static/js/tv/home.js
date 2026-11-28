/**
 * The TV app's Home: a hero that follows the focus, over the rows of app/home.
 *
 * Continue watching has 16:9 cards with their progress; every other row has posters (rows.js).
 * The hero changes once the focus has rested on a card for HERO_REST_MS, cross-fading its picture.
 * OK on a card opens its title screen; Play on a card in the library plays it on this TV. A row
 * that is not well formed is left out, never Home with it. After IDLE_MS with nothing pressed,
 * Home dims and drifts a little each DRIFT_MS against burn-in, as tv.js's own screens do; the
 * first press only wakes it.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var HERO_REST_MS = 300;
  var FADE_MS = 300;             // as long as the hero's cross-fade in tv-rows.css
  var IDLE_MS = 600000;
  var DRIFT_MS = 60000;
  var NEAR = 2;                  // rows either side of the focus whose pictures are kept
  // Stage lines, as tv-rows.css draws them: the first row's top, and where a lower row comes to.
  var FIRST_LINE = 560, TOP_LINE = 170;
  var KIND = { movie: 'Film', show: 'Show' };
  var LOOKS = ['tv-rest', 'tv-d1', 'tv-d2', 'tv-d3'];
  var NO_VIEWER = { viewer_gone: 1, no_viewer: 1 };

  var home = null;               // the Home on the screen, while there is one

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function move(node, how) { node.style.webkitTransform = node.style.transform = how; }
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame || function (fn) { return setTimeout(fn, 16); };

  /* ── the hero ── */

  function heroText(h, card, kick) {
    var text = h.text;
    text.textContent = '';
    if (kick) text.appendChild(element('div', 'tvh-kick', kick));
    text.appendChild(element('h1', 'tvh-title', String(card.title || '')));
    var meta = text.appendChild(element('div', 'tvh-meta'));
    var bits = [card.year, KIND[card.kind], card.state === 'downloading' ? 'Downloading' : ''];
    for (var i = 0; i < bits.length; i++) if (bits[i]) meta.appendChild(element('span', '', String(bits[i])));
    if (typeof card.progress === 'number' && card.progress > 0) {
      text.appendChild(element('div', 'tvh-bar')).appendChild(element('i')).style.width = Math.round(Math.min(1, card.progress) * 100) + '%';
    }
    // The words rise in again, as the picture fades.
    text.className = 'tvh-txt';
    void text.offsetWidth;
    text.className = 'tvh-txt is-swap';
  }

  /* A soft wash of the poster's colours behind it: drawn tiny and stretched, which costs no blur. */
  function wash(canvas, img) {
    var paint = canvas.getContext && canvas.getContext('2d');
    if (!paint) return;
    try { paint.drawImage(img, 0, 0, canvas.width, canvas.height); } catch (e) { /* It stays dark. */ }
  }

  function heroArt(h, poster) {
    var layer = element('div', 'tvh-art is-new');
    var shown = false;
    function show() {
      if (shown || h.gone) return;
      shown = true;
      raf(TV.safe(function () {
        layer.className = 'tvh-art';
        var old = h.art.children;
        for (var i = old.length - 1; i >= 0; i--) {
          if (old[i] === layer || old[i].className === 'tvh-art is-old') continue;
          var gone = old[i];
          gone.className = 'tvh-art is-old';
          setTimeout(function (node) { return function () { if (node.parentNode) node.parentNode.removeChild(node); }; }(gone), FADE_MS);
        }
      }));
    }
    if (poster) {
      var canvas = layer.appendChild(element('canvas', 'tvh-wash'));
      canvas.width = 32;
      canvas.height = 18;
      var img = layer.appendChild(element('img', 'tvh-poster'));
      img.alt = '';
      img.onload = TV.safe(function () { wash(canvas, img); show(); });
      img.onerror = TV.safe(function () { layer.removeChild(img); show(); });
      img.src = String(poster);
      // A slow picture does not hold up the words: the old one fades all the same.
      setTimeout(TV.safe(show), FADE_MS * 3);
    }
    h.art.appendChild(layer);
    if (!poster) show();
    else if (img.complete && img.naturalWidth) { wash(canvas, img); show(); }
  }

  function hero(h, card, kick) {
    if (!card || h.heroCard === card || (h.heroCard && card.ref && h.heroCard.ref === card.ref)) return;
    h.heroCard = card;
    heroArt(h, card.poster);
    heroText(h, card, kick);
  }

  function follow(h, card, kick) {
    clearTimeout(h.heroTimer);
    h.heroTimer = setTimeout(TV.safe(function () { hero(h, card, kick); }), HERO_REST_MS);
  }

  /* ── the rows ── */

  function scrollTo(h, at) {
    if (h.rowAt === at) return;
    h.rowAt = at;
    var top = 0;
    for (var i = 0; i < h.sections.length; i++) {
      if (i < at) top += TV.rows.height(h.sections[i]);
      h.sections[i].className = h.sections[i].className.replace(/ is-past/g, '') + (i < at ? ' is-past' : '');
    }
    move(h.rows, 'translateY(' + (at ? TOP_LINE - FIRST_LINE - top : 0) + 'px)');
    h.box.className = at ? 'tvh is-deep' : 'tvh';
  }

  function wakeNear(h, at) {
    for (var i = 0; i < h.sections.length; i++) TV.rows.wake(h.sections[i], Math.abs(i - at) <= NEAR);
  }

  function opts(h, row, at) {
    var title = String(row.title || '');
    return {
      wide: row.id === 'continue',
      chip: row.id === 'tonight' ? 'AI' : '',
      open: function (card) { if (card.ref) TV.screen.push('title', { ref: card.ref }); },
      onFocus: function (card, button, how) {
        if (how !== 'pointer') scrollTo(h, at);
        wakeNear(h, at);
        follow(h, card, title);
      },
    };
  }

  function message(h, title, words, button, go) {
    h.msg.textContent = '';
    h.msg.className = 'tvh-msg';
    h.msg.appendChild(element('h2', '', title));
    h.msg.appendChild(element('p', '', words));
    if (!button) return null;
    var row = TV.focus.row(h.msg.appendChild(element('div', 'tvh-btns')));
    var press = row.appendChild(element('button', 'tvh-btn', button));
    press.setAttribute('type', 'button');
    press.setAttribute('data-f', '');
    press.onclick = TV.safe(go);
    return press;
  }

  /* The focus comes down from the top bar to what has come, unless someone has moved it since. */
  function land(h, node) {
    if (!node || h.touched || TV.screen.top() !== 'home') return;
    var now = TV.focus.current();
    if (!now || !h.el.contains(now)) TV.focus.to(node);
  }

  function skeleton(h) {
    h.msg.textContent = '';
    h.msg.className = 'tvh-sk';
    for (var r = 0; r < 2; r++) {
      var row = h.msg.appendChild(element('div', 'tvh-sk-row'));
      for (var i = 0; i < 7; i++) row.appendChild(element('span', 'tvh-sk-card'));
    }
  }

  function failed(h, status) {
    var press = message(h, 'Home didn’t load', status === 0
      ? 'mediaman can’t be reached right now. Check the connection, then try again.'
      : 'Something went wrong on the server. Try again in a moment.', 'Try again', function () { load(h); });
    land(h, press);
  }

  function emptied(h) {
    var search = document.getElementById('tva-search');
    var can = Boolean(search && search.getAttribute('hidden') === null);
    var press = message(h, 'Nothing to watch yet', can
      ? 'The library is empty. Search for a film or a show and ask for it: it shows here as it downloads.'
      : 'The library is empty. Ask for a film or a show from your phone: it shows here as it downloads.',
    can ? 'Search' : '', function () { TV.screen.push('search'); });
    land(h, press);
  }

  function drawn(h, got) {
    h.msg.textContent = '';
    h.msg.className = 'tvh-msg is-off';
    var kept = [];
    for (var i = 0; i < got.rows.length; i++) {
      var row = got.rows[i];
      try {
        if (!row || !Array.isArray(row.items)) continue;
        var section = TV.rows.make(row, opts(h, row, kept.length));
        if (!TV.rows.cards(section).length) continue;
        kept.push({ section: section, row: row });
      } catch (e) {
        if (window.console && console.error) console.error(e);
      }
    }
    if (!kept.length) { emptied(h); return; }
    for (i = 0; i < kept.length; i++) {
      h.rows.appendChild(kept[i].section);
      h.sections.push(kept[i].section);
    }
    wakeNear(h, 0);
    var first = TV.rows.cards(h.sections[0])[0];
    var lead = got.hero && typeof got.hero === 'object' ? got.hero : first.mmCard;
    var ofFirst = lead === first.mmCard || (lead.ref && lead.ref === first.mmCard.ref);
    hero(h, lead, ofFirst ? String(kept[0].row.title || '') : '');
    land(h, first);
  }

  function load(h) {
    skeleton(h);
    TV.api.get('app/home', function (status, got) {
      if (h.gone) return;
      if (status === 200 && got && Array.isArray(got.rows)) drawn(h, got);
      else failed(h, status);
    });
  }

  /* ── playing from Home ── */

  function said(status, error) {
    if (status === 0) return 'mediaman can’t be reached. Check the connection, then try again.';
    if (error === 'too_many_streams') return 'Too much is playing on this account. Stop something, then try again.';
    if (status === 429) return 'Too many in a short time. Wait a moment, then try again.';
    if (status === 404) return 'That title is no longer in the library.';
    return 'That didn’t start. Try again in a moment.';
  }

  function play(card, confirm) {
    TV.api.post('play', { rating_key: String(card.rating_key), confirm: confirm }, function (status, got) {
      if (status === 200 && got.ok) {
        // The film comes with the next poll: this one now.
        if (window.MMTV && window.MMTV.tell) window.MMTV.tell();
        return;
      }
      if (status === 409 && got.error === 'in_use') {
        TV.dialog({
          title: String(got.title || 'Something') + ' is playing for ' + String(got.by || 'someone else') + '.',
          text: 'Stop it and play this?',
          buttons: [{ label: 'Cancel' }, { label: 'Play this', go: function () { play(card, true); } }],
          focus: 1,
        });
        return;
      }
      // people.js has it: who is watching is asked again.
      if (status === 409 && NO_VIEWER[got.error]) return;
      TV.toast(said(status, got.error));
    });
  }

  /* ── resting, against burn-in ── */

  var restTimer = null, resting = false, drift = 0;

  function look(name) {
    var root = document.documentElement;
    for (var i = 0; i < LOOKS.length; i++) root.classList.remove(LOOKS[i]);
    if (name) root.classList.add('tv-rest');
    if (name && name !== 'tv-rest') root.classList.add(name);
  }
  function rest() {
    var mode = window.MMTV && window.MMTV.mode ? window.MMTV.mode() : 'idle';
    if (home && TV.screen.top() === 'home' && mode === 'idle') {
      resting = true;
      look(drift % 4 ? LOOKS[drift % 4] : 'tv-rest');
      drift += 1;
    }
    restTimer = setTimeout(TV.safe(rest), DRIFT_MS);
  }
  function stir() {
    clearTimeout(restTimer);
    restTimer = null;
    if (resting) { resting = false; drift = 0; look(''); }
    if (home) restTimer = setTimeout(TV.safe(rest), IDLE_MS);
  }

  var pointedAt = '';
  document.addEventListener('keydown', TV.safe(stir), true);
  document.addEventListener('mousemove', TV.safe(function (e) {
    var at = e.clientX + ' ' + e.clientY;
    if (at === pointedAt) return;
    pointedAt = at;
    stir();
  }), false);
  if (window.MMTV && window.MMTV.onMode) window.MMTV.onMode(TV.safe(stir));

  /* ── the screen ── */

  TV.screen.add('home', {
    draw: function (el) {
      var box = el.appendChild(element('div', 'tvh'));
      var top = box.appendChild(element('div', 'tvh-hero'));
      var h = {
        el: el, box: box, art: top.appendChild(element('div', 'tvh-arts')), text: top.appendChild(element('div', 'tvh-txt')),
        rows: box.appendChild(element('div', 'tvh-rows')), msg: box.appendChild(element('div', 'tvh-msg is-off')),
        sections: [], rowAt: 0, heroCard: null, heroTimer: null, touched: false, gone: false,
      };
      el.appendChild(element('div', 'tvh-dim'));
      home = h;
      stir();
      load(h);
    },
    key: function (what) {
      var h = home;
      if (!h) return false;
      // The first press only wakes a resting Home; stir() has already been told of it.
      if (resting) return true;
      h.touched = true;
      if (what === 'play' || what === 'playpause') {
        var item = TV.focus.current();
        if (item && item.mmCard && item.mmCard.rating_key && h.el.contains(item)) { play(item.mmCard, false); return true; }
      }
      return false;
    },
    /* From a lower row, Back goes to the first row before it asks to leave. */
    back: function () {
      var h = home;
      if (!h || !h.rowAt || !h.sections.length) return false;
      var first = h.sections[0], all = TV.rows.cards(first), track = all[0] && all[0].parentNode;
      TV.focus.to(all[track && track.mmLast >= 0 && track.mmLast < all.length ? track.mmLast : 0]);
      return true;
    },
    leave: function () {
      if (!home) return;
      home.gone = true;
      clearTimeout(home.heroTimer);
      home = null;
      stir();
    },
  });
})();
