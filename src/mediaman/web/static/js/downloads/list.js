/* The rows of the Downloads panel: what is arriving now, each a poster that fills with colour, how
 * long until it is here, and Cancel. A list that is read again keeps its rows, its scroll and the
 * keyboard: what changed is written over, a new one fades in and a gone one folds away. Every
 * button says what it does in data-act, for panel.js to hear.
 *
 *   MM.downloads.list(box, home).draw(view, quiet)
 *
 * *box* is a <ul>; *home* takes the keyboard where its row has gone; *quiet* draws with no motion.
 * *view*: {rows, looked, setup, admin, outage, stops, asOf, loading, errors}: the rows as
 * downloading.js gives them as `arriving` and `looked`, in the order to show them, and errors by id.
 *
 *   MM.downloads.flow(box, wants, make, fill, quiet)
 *
 * The moving alone, for another list: *wants* are {k: its key, …} in order, make(want) builds a
 * row and fill(row, want) writes it over. *box* is positioned, and holds no other child.
 *   MM.downloads.poster(title, 'show' | 'film', url, className) is a title's small picture, or its tint.
 * Needs core/dom.js and downloads/say.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;
  var icon = window.MM.dom.icon;

  /* Only an address of this site is linked to. */
  function local(href) {
    return typeof href === 'string' && /^\/(?![\/\\])[^\t\n\r]*$/.test(href) ? href : '';
  }

  /* The tint a title's stand-in takes, the same wherever it is drawn. */
  function hue(name) {
    var abc = 'abcdefghijklmnopqrstuvwxyz0123456789._-@';
    var n = 0;
    String(name).toLowerCase().split('').forEach(function (ch) { n = (n * 31 + abc.indexOf(ch) + 2) % 9973; });
    return n % 6;
  }

  function poster(title, kind, url, cls) {
    var art = el('span', cls, null, { 'data-tint': String(hue(title || '')), 'data-tv': kind === 'show' ? '' : null });
    if (!local(url)) { art.setAttribute('data-noart', ''); return art; }
    art.appendChild(el('img', '', null, { alt: '', loading: 'lazy', draggable: 'false', 'data-broken-on-error': '', src: url }));
    return art;
  }

  function text(node, words) { if (node.textContent !== words) node.textContent = words; }

  /* Builds a part of a row anew only where what it is built from changed. */
  function put(node, from, build) {
    var sig = JSON.stringify(from);
    if (node._sig === sig) return;
    node._sig = sig;
    node.textContent = '';
    build().forEach(function (kid) { if (kid) node.appendChild(kid); });
  }

  /* ── One row ── */

  function makeRow(looked) {
    return el('li', 'dlp-row' + (looked ? ' is-looked' : ''), [
      el('div', 'dlp-row__main', [
        el('span', 'dlp-row__art', null, { 'aria-hidden': 'true' }),
        el('div', 'dlp-row__text', [el('span', 'dlp-row__name'), el('span', 'dlp-row__when'), el('span', 'dlp-row__sub')])
      ]),
      looked ? el('div', 'dlp-row__acts', [
        el('button', 'btn btn--sm dlp-cancel', 'Look now', { type: 'button', 'data-act': 'look' }),
        el('button', 'btn btn--sm dlp-cancel', 'Stop looking', { type: 'button', 'data-act': 'cancel' })
      ]) : el('button', 'btn btn--sm dlp-cancel', 'Cancel', { type: 'button', 'data-act': 'cancel' }),
      el('p', 'dlp-error', null, { role: 'alert' })
    ]);
  }

  function fillRow(row, item, view) {
    var part = function (name) { return row.querySelector('.dlp-row__' + name); };
    var looked = !!item.seasons;
    var says = looked ? D.looked(item, view.outage, view.setup, view.admin) : D.arrival(item, view.outage);
    put(part('art'), [item.title, item.kind, item.poster_url], function () {
      return [poster(item.title, item.kind, item.poster_url, 'dlp-poster is-grey'), poster(item.title, item.kind, item.poster_url, 'dlp-poster is-colour')];
    });
    part('art').style.setProperty('--fill', String(Math.max(0, Math.min(100, item.percent || 0))));
    put(part('name'), [item.title, item.href], function () {
      return [local(item.href) ? el('a', '', item.title, { href: item.href, 'data-act': 'open' }) : el('span', '', item.title)];
    });
    text(part('when'), says.when);
    text(part('sub'), says.sub);
    var button = function (act, there, name) {
      var node = row.querySelector('[data-act="' + act + '"]');
      node.hidden = !there;
      node.setAttribute('aria-label', name);
    };
    button('cancel', item.cancel, (looked ? 'Stop looking for ' : 'Cancel ') + item.title);
    if (looked) button('look', item.look, 'Look now for ' + item.title);
    var error = row.querySelector('.dlp-error');
    text(error, view.errors[item.id] || '');
    error.hidden = !view.errors[item.id];
  }

  /* ── What the list holds ── */

  function wantsOf(view) {
    var wants = D.notes(view.outage, view.stops, view.admin, view.asOf).map(function (note, i) {
      return { k: 'outage' + (i || ''), t: 'outage', note: note };
    });
    if (view.loading) return wants.concat([0, 1].map(function (i) { return { k: 'skel' + i, t: 'skel' }; }));
    // Under a note that something is out, an invitation to find something would jar.
    if (!view.rows.length && !view.looked.length) return wants.length ? wants : [{ k: 'none', t: 'none' }];
    var row = function (item) { return { k: item.id, t: 'row', item: item }; };
    return wants.concat(view.rows.map(row), view.looked.length ? [{ k: 'still', t: 'still' }] : [], view.looked.map(row));
  }

  function make(want) {
    if (want.t === 'row') return makeRow(!!want.item.seasons);
    if (want.t === 'still') return el('li', 'dlp-still', el('h3', '', 'Still looking'));
    if (want.t === 'skel') return el('li', 'dlp-skel', [el('span', 'skel'), el('span', '', [el('span', 'skel skel--line'), el('span', 'skel skel--line')])], { 'aria-hidden': 'true' });
    return el('li');
  }

  function fill(node, want, view) {
    if (want.t === 'row') fillRow(node, want.item, view);
    else if (want.t === 'none') {
      put(node, [], function () {
        return [el('div', 'dlp-empty', [
          icon('i-film'), el('h3', '', 'Nothing is downloading'), el('p', '', 'What you ask for shows up here while it comes in.'),
          el('button', 'btn btn--primary', [icon('i-magnifying-glass'), 'Find something'], { type: 'button', 'data-act': 'search' })
        ])];
      });
    } else if (want.t === 'outage') {
      var o = want.note;
      put(node, o, function () {
        return [el('div', 'dlp-outage is-' + o.tone, [
          icon('i-triangle-exclamation'),
          el('span', 'dlp-outage__text', [el('b', '', o.title), o.line ? el('span', '', o.line) : null]),
          o.retry || o.link ? el('span', 'dlp-outage__acts', [
            o.retry ? el('button', 'btn btn--sm btn--secondary', 'Try again', { type: 'button', 'data-act': 'reach' }) : null,
            o.link ? el('a', 'btn btn--sm btn--secondary', o.link.text, { href: o.link.href, 'data-act': 'open' }) : null
          ]) : null
        ], { role: 'status' })];
      });
    }
  }

  /* ── Rows that move ── */

  var SLIDE_MS = 320;

  function flow(box, wants, make, fill, quiet) {
    var have = {};
    var before = [];
    Array.prototype.slice.call(box.children).forEach(function (n) {
      if (n._gone) return;
      have[n.getAttribute('data-k')] = n;
      before.push(n.getAttribute('data-k'));
    });
    var keys = wants.map(function (w) { return w.k; });
    if (keys.join('\n') === before.join('\n')) {
      wants.forEach(function (w) { fill(have[w.k], w); });
      return;
    }
    var move = !quiet && !window.matchMedia('(prefers-reduced-motion: reduce)').matches && box.getClientRects().length > 0;
    var top = move ? box.getBoundingClientRect().top : 0;
    var height = move ? box.offsetHeight : 0;
    var was = {};
    if (move) {
      before.forEach(function (k) {
        var r = have[k].getBoundingClientRect();
        was[k] = { y: r.top - top, x: r.left, h: r.height };
      });
    }
    var gone = before.filter(function (k) { return keys.indexOf(k) < 0; }).map(function (k) { return have[k]; });
    // The next row's button comes to where the one of a row that goes stood.
    var pressable = !quiet && gone.some(function (node) { return !!node.querySelector('.dlp-cancel'); });
    var still = pressable ? window.MM.dom.moving(undefined, box) : null;
    var at = null;
    wants.forEach(function (w) {
      var node = have[w.k];
      if (!node) {
        node = make(w);
        node.setAttribute('data-k', w.k);
        node._new = true;
      }
      fill(node, w);
      var next = at ? at.nextSibling : box.firstChild;
      if (node !== next) box.insertBefore(node, next);
      at = node;
    });
    gone.forEach(function (node) {
      if (!move) { node.remove(); return; }
      var w = was[node.getAttribute('data-k')];
      node._gone = true;
      node.inert = true;
      Object.assign(node.style, { position: 'absolute', left: '0', right: '0', top: w.y + 'px', height: w.h + 'px', overflow: 'hidden' });
      node.animate({ opacity: [1, 0], transform: ['none', 'scale(.98)'] }, { duration: 140, easing: 'ease-out', fill: 'forwards' })
        .onfinish = function () { node.remove(); };
    });
    var all = Array.prototype.filter.call(box.children, function (n) { return !n._gone; });
    if (move) slide(box, all, was, height);
    all.forEach(function (n) { delete n._new; });
    if (still && move) window.setTimeout(still, SLIDE_MS);
    else if (still) still();
  }

  function slide(box, nodes, was, height) {
    var top = box.getBoundingClientRect().top;
    var push = getComputedStyle(document.documentElement).getPropertyValue('--ease-push').trim() || 'ease-out';
    var far = null;
    var most = 90;
    nodes.forEach(function (node) {
      if (node._new) {
        node.animate({ opacity: [0, 1], transform: ['translateY(6px)', 'none'] }, { duration: 220, delay: 60, easing: 'ease-out', fill: 'backwards' });
        return;
      }
      var w = was[node.getAttribute('data-k')];
      if (!w) return;
      var r = node.getBoundingClientRect();
      var dy = w.y - (r.top - top);
      var dx = w.x - r.left;
      if (Math.abs(dy) <= 0.5 && Math.abs(dx) <= 0.5) return;
      if (Math.abs(dy) > most) { most = Math.abs(dy); far = node; }
      node.animate({ transform: ['translate(' + dx + 'px,' + dy + 'px)', 'none'] }, { duration: SLIDE_MS, easing: push });
    });
    // The one that went furthest is lit on its way, so the eye can follow it.
    if (far) {
      far.classList.remove('is-travelling');
      void far.offsetWidth;
      far.classList.add('is-travelling');
    }
    if (Math.abs(box.offsetHeight - height) > 1) box.animate({ height: [height + 'px', box.offsetHeight + 'px'] }, { duration: 300, easing: push });
  }

  D.flow = flow;
  D.poster = poster;
  D.list = function (box, home) {
    return {
      draw: function (view, quiet) {
        var active = document.activeElement;
        var had = active && box.contains(active) ? { node: active, row: active.closest('[data-k]'), act: active.getAttribute('data-act') } : null;
        flow(box, wantsOf(view), make, function (node, want) { fill(node, want, view); }, quiet);
        if (!had || (document.activeElement === had.node && !(had.row && had.row._gone))) return;
        // A row that was moved, or a part of one that was built anew, has dropped the keyboard.
        var row = had.row && had.row.parentNode && !had.row._gone ? had.row : null;
        (row && row.querySelector('[data-act="' + had.act + '"]') || home).focus({ preventScroll: true });
      }
    };
  };
})();
