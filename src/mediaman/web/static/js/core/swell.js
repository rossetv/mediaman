/**
 * core/swell.js — a glass island's edge swelling round what the pointer is on, as one liquid
 * outline with the island (_swell.css).
 *
 *   MM.swell.attach(isle, opts?)
 *     Swells *isle* round its items. Returns { update() }, to call when something the options
 *     read has changed. opts:
 *       items()   the items in it, in order (default: the island alone, as one item)
 *       held()    an item to swell round while no pointer or keyboard is on the island
 *       barred()  true while the island must not swell at all
 *       skin      '::before' where that pseudo-element draws the island's glass
 *
 *   MM.swell.aim(spots, p)    where the swell stands for a pointer at p (the maths, for tests)
 *
 * A mouse's swell follows the pointer across the island and between its items, on a soft
 * spring, leaning and stretching along its speed; it rises out of the island's edge as the
 * pointer comes and sinks back into it as it goes. The keyboard's sits on the focused item
 * without leaning, and a finger's press lights its item with a short pulse. Never with reduced
 * motion or forced colours. At rest no frame runs.
 */
(function () {
  'use strict';
  var MM = window.MM = window.MM || {};
  var NS = 'http://www.w3.org/2000/svg';
  // Room round the island in the layer: the swell's reach past its edge. No more, as in a scroller
  // the layer's box adds to what scrolls; the blur that merges the two draws past it (FAR).
  var M = 6;
  var FAR = 24;
  // How far the swell stands out past the island's edge.
  var RISE = 5;
  // A spring a little under critical (24 rad/s, damping .72): one overshoot of about 4%, at rest in
  // about .4 s, close enough behind the pointer to flow with it rather than lag.
  var K = 576;
  var C = 2 * 0.72 * Math.sqrt(K);
  // Sinking back, a softer one with no bounce (17 rad/s, damping .9): it drains out of sight over
  // about as long as it took to rise.
  var SINK_K = 300;
  var SINK_C = 2 * 0.9 * Math.sqrt(SINK_K);
  // At this speed (px/s) and over, the swell leans and stretches all it will: longer by STRETCH,
  // flatter by a third of that, and its outline leaning by LEAN (the tangent, about 7 degrees).
  var FAST = 2000;
  var STRETCH = 0.18;
  var LEAN = 0.12;
  // Between two items the swell lingers a little over each: 0 not at all, under 1 never stops.
  var PULL = 0.35;
  // A press lights its item this long before it sinks back.
  var PULSE = 220;
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  var forced = window.matchMedia('(forced-colors: active)');
  var all = [];
  var made = 0;

  // Where the swell stands round an item from left to left + width: a centre it may take from a
  // to b, as wide as w, in a swell `grown` tall. A wide item has the swell follow the pointer
  // along it; a narrow one holds it at its middle.
  function spot(left, width, grown) {
    var w = Math.max(grown, Math.min(width + 2 * RISE, grown * 2.2));
    var a = left + w / 2;
    var b = left + width - w / 2;
    if (a > b) a = b = left + width / 2;
    return { a: a, b: b, w: w };
  }

  // The centre and width for a pointer at p over spots in order: continuous across the whole
  // island, the pointer's own along an item, eased between two with a little pull to each.
  function aim(spots, p) {
    var first = spots[0];
    if (p <= first.a) return { x: first.a, w: first.w };
    for (var i = 0; i < spots.length; i++) {
      var s = spots[i];
      if (p <= s.b) return { x: Math.max(p, s.a), w: s.w };
      var n = spots[i + 1];
      if (!n) return { x: s.b, w: s.w };
      if (p < n.a) {
        var t = (p - s.b) / (n.a - s.b);
        var e = t - PULL * Math.sin(2 * Math.PI * t) / (2 * Math.PI);
        return { x: s.b + e * (n.a - s.b), w: s.w + e * (n.w - s.w) };
      }
    }
    return { x: first.a, w: first.w };
  }

  // A pill from left x, top y, w by h, as a path.
  function pill(x, y, w, h) {
    var r = h / 2;
    var n = function (v) { return v.toFixed(2); };
    return 'M ' + n(x + r) + ' ' + n(y) + ' H ' + n(x + w - r) + ' A ' + n(r) + ' ' + n(r) + ' 0 0 1 ' + n(x + w - r) + ' ' + n(y + h) +
      ' H ' + n(x + r) + ' A ' + n(r) + ' ' + n(r) + ' 0 0 1 ' + n(x + r) + ' ' + n(y) + ' Z';
  }

  function svg(tag, attrs, parent) {
    var node = document.createElementNS(NS, tag);
    Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    return parent ? parent.appendChild(node) : node;
  }

  // The layer, under the island's contents, draws the island while it swells (is-swelled): the
  // glass of both; the island's shadow, kept off the swell; and one outline round the island (red) and the
  // swell (blue), which a blur and a cut of its alpha merge into one shape.
  function layer(id) {
    var box = document.createElement('div');
    box.className = 'swell';
    box.setAttribute('aria-hidden', 'true');
    var glass = box.appendChild(document.createElement('span'));
    glass.className = 'swell__glass';
    // Over the glass, so the glass never blurs it in.
    var shade = box.appendChild(document.createElement('span'));
    shade.className = 'swell__shade';
    var shape = svg('svg', { class: 'swell__shape', focusable: 'false' }, box);
    var goo = svg('filter', { id: id, filterUnits: 'userSpaceOnUse', 'color-interpolation-filters': 'sRGB' }, shape);
    [
      ['feGaussianBlur', { in: 'SourceGraphic', stdDeviation: '4.5', result: 'soft' }],
      ['feColorMatrix', { in: 'soft', type: 'matrix', values: '0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 30 -14', result: 'shape' }],
      ['feMorphology', { in: 'shape', operator: 'erode', radius: '1', result: 'inner' }],
      ['feComposite', { in: 'shape', in2: 'inner', operator: 'out', result: 'rim' }],
      ['feOffset', { in: 'shape', dy: '2', result: 'shape-down' }],
      ['feComposite', { in: 'rim', in2: 'shape-down', operator: 'out', result: 'rim-top' }],
      ['feOffset', { in: 'inner', dy: '1', result: 'inner-down' }],
      ['feComposite', { in: 'inner', in2: 'inner-down', operator: 'out', result: 'sheen' }],
      ['feFlood', { class: 'swell__fill' }], ['feComposite', { in2: 'shape', operator: 'in', result: 'fill' }],
      ['feFlood', { class: 'swell__sheen' }], ['feComposite', { in2: 'sheen', operator: 'in', result: 'sheen-lit' }],
      ['feFlood', { class: 'swell__edge' }], ['feComposite', { in2: 'rim', operator: 'in', result: 'edge' }],
      ['feFlood', { class: 'swell__lit' }], ['feComposite', { in2: 'rim-top', operator: 'in', result: 'lit' }],
    ].forEach(function (p) { svg(p[0], p[1], goo); });
    var merge = svg('feMerge', {}, goo);
    ['fill', 'sheen-lit', 'edge', 'lit'].forEach(function (n) { svg('feMergeNode', { in: n }, merge); });
    var g = svg('g', { filter: 'url(#' + id + ')' }, shape);
    return {
      box: box, shade: shade, glass: glass, goo: goo,
      blob: svg('rect', { class: 'swell__blob', fill: '#00f' }, g),
      isle: svg('rect', { class: 'swell__isle', fill: '#f00' }, g),
    };
  }

  function attach(isle, opts) {
    opts = opts || {};
    var items = opts.items || function () { return [isle]; };
    var parts = layer('swell-' + (++made));
    var box = parts.box;
    isle.before(box);
    if (opts.skin) isle.classList.add('swell-skin');
    var x = spring();
    var w = spring();
    var h = spring();
    var self = { isle: isle, update: schedule, hover: false, px: 0, keyed: null, pressed: null, itemOf: itemOf, press: press };
    var on = false;
    var still = false;
    var frame = 0;
    var last = 0;
    var placed = '';

    var tx = 0;
    var ty = 0;
    var glassy = false;
    var dressed = '';
    var timer = 0;

    function spring() { return { v: 0, vel: 0, to: 0 }; }
    function step(s, dt, k, c) {
      s.vel += (k * (s.to - s.v) - c * s.vel) * dt;
      s.v += s.vel * dt;
    }
    function snap(s, v) { s.v = s.to = v; s.vel = 0; }
    function resting(s) { return Math.abs(s.to - s.v) < 0.05 && Math.abs(s.vel) < 0.05; }
    function list() { return Array.prototype.slice.call(items()); }
    function itemOf(node) {
      var found = null;
      list().forEach(function (item) { if (item.contains(node)) found = item; });
      return found;
    }
    function press(item) {
      self.pressed = item;
      schedule();
      window.clearTimeout(timer);
      timer = window.setTimeout(function () { self.pressed = null; schedule(); }, PULSE);
    }
    function barred() { return calm.matches || forced.matches || !isle.isConnected || !!(opts.barred && opts.barred()); }
    // Round a pointer's x, else an item: the one pressed, the keyboard's, or one held open.
    function want() {
      if (self.hover) return { px: self.px };
      var item = self.pressed || self.keyed || (opts.held && opts.held());
      return item ? { item: item, still: item !== self.pressed } : null;
    }
    function schedule() {
      if (!frame) frame = window.requestAnimationFrame(tick);
    }
    // Gone, the layer takes no room, so it never widens the page.
    function off() {
      on = false;
      last = 0;
      placed = '';
      isle.classList.add('swell-calm');
      isle.classList.remove('is-swelled');
      box.classList.remove('is-on');
      // Its own look comes back in this frame's style, then its fades are its own again.
      void window.getComputedStyle(isle, opts.skin || null).backgroundColor;
      isle.classList.remove('swell-calm');
      box.style.width = box.style.height = '0px';
    }
    function px(n) { return n.toFixed(2) + 'px'; }
    function rect(el, left, top, width, height) {
      el.setAttribute('x', left.toFixed(2));
      el.setAttribute('y', top.toFixed(2));
      el.setAttribute('width', width.toFixed(2));
      el.setAttribute('height', height.toFixed(2));
      el.setAttribute('rx', (Math.min(width, height) / 2).toFixed(2));
    }
    // The island's own box: where a pseudo-element draws it, the element's less that one's insets.
    function skinRect(look) {
      var r = isle.getBoundingClientRect();
      if (!opts.skin) return r;
      var t = parseFloat(look.top) || 0;
      var l = parseFloat(look.left) || 0;
      var b = parseFloat(look.bottom) || 0;
      var rt = parseFloat(look.right) || 0;
      return { left: r.left + l, top: r.top + t, width: r.width - l - rt, height: r.height - t - b };
    }
    // The island's look, taken as it starts to swell, before the layer draws it in its place.
    function dress(look) {
      var edged = parseFloat(look.borderLeftWidth) > 0;
      var blur = look.backdropFilter || look.webkitBackdropFilter || 'none';
      glassy = blur !== 'none';
      box.style.setProperty('--swell-fill', look.backgroundColor || 'transparent');
      box.style.setProperty('--swell-edge', edged ? look.borderLeftColor : 'transparent');
      box.style.setProperty('--swell-lit', edged ? look.borderTopColor : 'transparent');
      box.style.setProperty('--swell-blur', blur);
      box.style.setProperty('--swell-shadow', look.boxShadow || 'none');
      box.style.setProperty('--swell-r', px(Math.min(parseFloat(look.borderTopLeftRadius) || 0, 999)));
      parts.glass.style.display = glassy ? '' : 'none';
    }

    function tick(now) {
      frame = 0;
      if (barred()) { if (on) off(); self.pressed = null; return; }
      var aimed = want();
      if (!aimed && !on) return;
      // Every measure before any change, so a frame lays the page out once.
      var look = window.getComputedStyle(isle, opts.skin || null);
      var R = skinRect(look);
      var L = box.getBoundingClientRect();
      var spots = [];
      var target = null;
      var ox = R.left - M;
      var oy = R.top - M;
      var grown = R.height + 2 * RISE;
      var hidden = Math.max(8, R.height - 6);
      if (aimed && aimed.item) {
        var r = aimed.item.getBoundingClientRect();
        var s = spot(r.left - ox, r.width, grown);
        if (aimed.item.isConnected && r.width) target = { x: (s.a + s.b) / 2, w: s.w };
      } else if (aimed) {
        list().forEach(function (item) {
          var r = item.getBoundingClientRect();
          if (item.isConnected && r.width) spots.push(spot(r.left - ox, r.width, grown));
        });
        if (spots.length) target = aim(spots, aimed.px - ox);
      }
      if (!R.width || (aimed && !target && !on)) { if (on) off(); return; }
      var dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60;
      last = now;
      if (target) {
        still = !!aimed.still;
        // Out of sight inside the island, or all but sunk back in, it starts where it is aimed;
        // once out, it flows there.
        if (!on || (h.to < grown && h.v <= hidden + 1)) {
          snap(x, target.x);
          snap(w, Math.max(target.w - 14, hidden));
          snap(h, hidden);
        }
        x.to = target.x;
        w.to = target.w;
        h.to = grown;
      } else {
        w.to = hidden;
        h.to = hidden;
      }
      // Four short steps: one of a slow frame's whole length shakes before it rests.
      var stiff = target ? K : SINK_K;
      var damp = target ? C : SINK_C;
      for (var n = 0; n < 4; n++) { step(x, dt / 4, stiff, damp); step(w, dt / 4, stiff, damp); step(h, dt / 4, stiff, damp); }
      if (!target && h.v <= hidden + 0.5) { off(); return; }

      // Its speed leans it and draws it out, the keyboard's aside.
      var fast = still ? 0 : Math.min(1, Math.abs(x.vel) / FAST);
      var k = (x.vel < 0 ? -1 : 1) * LEAN * fast;
      var bh = h.v * (1 - STRETCH * fast / 3);
      var bw = Math.max(w.v * (1 + STRETCH * fast), bh);
      // Its ends stand out past the island's no further than its rise: it presses against them.
      var left = Math.max(x.v - bw / 2, M - RISE);
      var right = Math.min(x.v + bw / 2, M + R.width + RISE);
      if (right - left < bh) {
        if (left === M - RISE) right = left + bh;
        else left = right - bh;
      }
      var bx = left;
      bw = right - left;
      var by = M + R.height / 2 - bh / 2;

      var at = [R.width, R.height].join();
      if (!on) dress(look);
      if (at !== placed) {
        placed = at;
        box.style.width = px(R.width + 2 * M);
        box.style.height = px(R.height + 2 * M);
        box.style.setProperty('--m', M + 'px');
        box.style.setProperty('--iw', px(R.width));
        box.style.setProperty('--ih', px(R.height));
        rect(parts.isle, M, M, R.width, R.height);
        parts.isle.setAttribute('rx', (Math.min(parseFloat(look.borderTopLeftRadius) || 0, R.height / 2)).toFixed(2));
        parts.goo.setAttribute('x', -FAR);
        parts.goo.setAttribute('y', -FAR);
        parts.goo.setAttribute('width', R.width + 2 * (M + FAR));
        parts.goo.setAttribute('height', R.height + 2 * (M + FAR));
      }
      // The layer is moved over the island by a transform alone, from wherever it stands.
      var nx = ox - (L.left - tx);
      var ny = oy - (L.top - ty);
      if (Math.abs(nx - tx) > 0.01 || Math.abs(ny - ty) > 0.01) {
        tx = nx;
        ty = ny;
        box.style.transform = 'translate(' + px(tx) + ', ' + px(ty) + ')';
      }
      rect(parts.blob, bx, by, bw, bh);
      parts.blob.setAttribute('transform', 'matrix(1 0 ' + (-k).toFixed(4) + ' 1 ' + (k * (by + bh / 2)).toFixed(2) + ' 0)');
      box.style.setProperty('--px', px(bx));
      box.style.setProperty('--py', px(by));
      box.style.setProperty('--pw', px(bw));
      box.style.setProperty('--ph', px(bh));
      // The island's shadow falls round the swell, not under it.
      parts.shade.style.clipPath = 'path(evenodd, "M -999 -999 H 9999 V 9999 H -999 Z ' + pill(bx - M, by - M, bw, bh) + '")';
      if (!on) {
        on = true;
        isle.classList.add('is-swelled');
        box.classList.add('is-on');
      }
      // At rest the frames stop, and the next move's first frame starts its clock afresh.
      if (resting(x) && resting(w) && resting(h)) last = 0;
      else schedule();
    }

    if (window.ResizeObserver) new window.ResizeObserver(function () { if (on) schedule(); }).observe(isle);
    all.push(self);
    return self;
  }

  function owner(node) {
    all = all.filter(function (s) { return s.isle.isConnected; });
    for (var i = 0; i < all.length; i++) if (all[i].isle.contains(node)) return all[i];
    return null;
  }
  function pointed(e) {
    if (e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
    var mine = owner(e.target);
    all.forEach(function (s) {
      if (s === mine) {
        if (s.hover && s.px === e.clientX) return;
        s.hover = true;
        s.px = e.clientX;
        s.update();
      } else if (s.hover) {
        s.hover = false;
        s.update();
      }
    });
  }
  document.addEventListener('pointerover', pointed, { passive: true });
  document.addEventListener('pointermove', pointed, { passive: true });
  document.addEventListener('pointerout', function (e) {
    if (e.relatedTarget) return;
    all.forEach(function (s) { if (s.hover) { s.hover = false; s.update(); } });
  }, { passive: true });
  // A finger's press lights its item with a pulse, and leaves the tap and the scroll to the page.
  document.addEventListener('pointerdown', function (e) {
    if (e.pointerType !== 'touch') return;
    var s = owner(e.target);
    var item = s && s.itemOf(e.target);
    if (item) s.press(item);
  }, { passive: true });
  document.addEventListener('focusin', function (e) {
    all.forEach(function (s) {
      var item = s.isle.contains(e.target) ? s.itemOf(e.target) : null;
      var keyed = item && item === e.target && item.matches(':focus-visible') ? item : null;
      if (keyed !== s.keyed) { s.keyed = keyed; s.update(); }
    });
  });
  document.addEventListener('focusout', function () {
    all.forEach(function (s) { if (s.keyed) { s.keyed = null; s.update(); } });
  });
  [calm, forced].forEach(function (query) {
    if (query.addEventListener) query.addEventListener('change', function () { all.forEach(function (s) { s.update(); }); });
  });

  MM.swell = { attach: attach, aim: aim, spot: spot };
})();
