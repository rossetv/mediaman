/* The moves of the Downloads panel as it is drawn again (list.js). What stands in it is measured
 * before the drawing and after, and slid from where it was: a title that changes group, one that
 * comes, one that goes and what closes up after it. On MM.downloads.moves:
 *
 *   take(box)                 how it all stands
 *   run(box, was, places)     after the drawing: with *places* false only what a title has newly
 *                             got is shown, and nothing is slid
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};

  var MOVE_MS = 320;
  var FAR_MS = 450;
  var PUSH = 'cubic-bezier(.32, .72, 0, 1)';
  var OUT = 'cubic-bezier(.2, .8, .2, 1)';
  var PARTS = '.sh, .tr, .dl-head, .la-more, .dl-quiet, .dl-stop';
  var UNCUT = 'inset(-9px 0 0 0 round 14px)';
  var CUT = 'inset(-9px 0 100% 0 round 14px)';

  function is(node, name) { return node.classList.contains(name); }

  function keyOf(node) {
    if (is(node, 'sh')) return 's:' + node.getAttribute('data-row');
    if (is(node, 'tr')) return 't:' + node.getAttribute('data-row');
    return node.getAttribute('data-key');
  }

  function there(node) {
    var out = {};
    Array.prototype.forEach.call(node.querySelectorAll('.dl-eps'), function (list) {
      out[list.getAttribute('data-key')] = Array.prototype.filter.call(list.children, function (li) {
        return !!li.querySelector('.is-there');
      }).map(function (li) { return li.getAttribute('data-key'); });
    });
    return out;
  }

  function take(box) {
    var from = box.getBoundingClientRect();
    var out = {};
    Array.prototype.forEach.call(box.querySelectorAll(PARTS), function (node) {
      if (node._gone) return;
      var r = node.getBoundingClientRect();
      out[keyOf(node)] = {
        node: node, x: r.left - from.left, y: r.top - from.top, w: r.width, h: r.height,
        group: node.parentNode.getAttribute('data-key'), state: node.getAttribute('data-state'),
        play: !!node.querySelector('.sh__play'), eps: there(node)
      };
    });
    return out;
  }

  function animate(node, frames, ms, easing, fill) {
    return node.animate(frames, { duration: ms, easing: easing, fill: fill || 'none' });
  }

  /* What has left stands where it was while it goes, out of the way of what closes up. */
  function ghost(box, was) {
    var node = was.node;
    var tray = is(node, 'tr');
    node._gone = true;
    node.inert = true;
    node.setAttribute('aria-hidden', 'true');
    node.removeAttribute('id');
    var style = node.style;
    style.position = 'absolute';
    style.left = was.x + (box.scrollLeft || 0) + 'px';
    style.top = was.y + (box.scrollTop || 0) + 'px';
    style.width = was.w + 'px';
    style.height = was.h + 'px';
    style.margin = '0';
    style.zIndex = '0';
    style.pointerEvents = 'none';
    // Not first nor last, which are spaced as such.
    box.insertBefore(node, box.firstChild && box.firstChild.nextSibling);
    var frames = tray ? [{ clipPath: UNCUT, opacity: 1 }, { clipPath: CUT, opacity: 0 }]
      : [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.92)' }];
    animate(node, frames, tray ? MOVE_MS * 0.75 : 200, OUT, 'forwards').onfinish = function () { node.remove(); };
  }

  function arrive(node) {
    animate(node, is(node, 'tr') ? [{ clipPath: CUT }, { clipPath: UNCUT }]
      : [{ opacity: 0, transform: 'scale(.92)' }, { opacity: 1, transform: 'none' }], MOVE_MS, PUSH);
  }

  function slide(a, b) {
    var node = b.node;
    var dx = a.x - b.x, dy = a.y - b.y;
    if (Math.abs(dx) + Math.abs(dy) > 1) {
      // A tray takes its poster's time to another group, so that they go together, but stays under it.
      var far = a.group !== b.group;
      if (far && is(node, 'sh')) node.style.zIndex = '3';
      var run = animate(node, [{ transform: 'translate(' + dx + 'px,' + dy + 'px)' }, { transform: 'none' }], far ? FAR_MS : MOVE_MS, PUSH);
      node._move = run;
      run.onfinish = function () { node.style.zIndex = ''; };
    }
    // A tray that holds more opens to it.
    if (is(node, 'tr') && a.h < b.h - 1) {
      animate(node, [{ clipPath: 'inset(-9px 0 ' + (b.h - a.h) + 'px 0 round 14px)' }, { clipPath: UNCUT }], MOVE_MS, PUSH);
    }
  }

  /* What a title has newly got: its new word, mark and step, a Play button, an episode. */
  function news(a, b) {
    var node = b.node;
    if (a.state !== b.state) {
      Array.prototype.forEach.call(node.querySelectorAll('.sh__word, .sh__badge, .sh__step'), function (part) {
        animate(part, [{ opacity: 0 }, { opacity: 1 }], 250, OUT);
      });
    }
    var play = !a.play && b.play && node.querySelector('.sh__play');
    if (play) animate(play, [{ transform: 'scale(0)', opacity: 0 }, { transform: 'scale(1.12)', opacity: 1 }, { transform: 'none', opacity: 1 }], 400, OUT);
    Object.keys(b.eps).forEach(function (season) {
      // Another season's tiles are not episodes that just landed.
      if (!a.eps[season]) return;
      b.eps[season].forEach(function (key) {
        if (a.eps[season].indexOf(key) >= 0) return;
        var tile = node.querySelector('[data-key="' + season + '"] > [data-key="' + key + '"] > .dl-ep');
        if (tile) animate(tile, [{ transform: 'scale(.7)' }, { transform: 'scale(1.08)' }, { transform: 'none' }], 400, OUT);
      });
    });
  }

  function run(box, was, places) {
    // Measured as it will rest, not part of the way there.
    if (places) {
      Array.prototype.forEach.call(box.querySelectorAll(PARTS), function (node) {
        if (node._move && node._move.cancel) node._move.cancel();
        if (node._move) node.style.zIndex = '';
        node._move = null;
      });
    }
    var now = take(box);
    Object.keys(now).forEach(function (key) {
      var a = was[key], b = now[key];
      if (!b.node.animate) return;
      if (!a) {
        if (places) arrive(b.node);
        return;
      }
      if (places) slide(a, b);
      news(a, b);
    });
    if (!places) return;
    Object.keys(was).forEach(function (key) {
      var node = was[key].node;
      if (!now[key] && !node.isConnected && node.animate && (is(node, 'sh') || is(node, 'tr'))) ghost(box, was[key]);
    });
  }

  D.moves = { take: take, run: run, FAR_MS: FAR_MS };
})();
