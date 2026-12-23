/* Watch: the Storage panel's Activity tab, for admins: what the server is busy with, the line
 * down and up, CPU and memory by app, now and over a period. Asks /api/activity every two
 * seconds while the tab is on show and nothing when it is not. Every graph is drawn here, in
 * SVG; one grows into the panel to be read closely. Needs watch/core.js and watch/space.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var byId = core.byId;
  var el = core.el;
  var toArray = core.toArray;
  var MM = window.MM;

  var pane = byId('space-activity');
  var root = byId('space');
  if (!pane || !root) return;
  var panel = root.querySelector('.space__panel');
  var foot = root.querySelector('.act-foot');
  var SVG = 'http://www.w3.org/2000/svg';

  var EVERY = 2000;
  var ROLL_MS = 420;
  var ROLL_PX = 4;
  var BAR_MS = 800;
  var RETRY_SEEN_MS = 600;
  var EASE_OUT = 'cubic-bezier(.2,.8,.2,1)'; // --ease-out
  var PERIODS = [
    { id: 'live', label: 'Live', span: 60, note: 'the last minute', every: EVERY },
    { id: '1h', label: '1 h', span: 3600, note: 'the last hour', every: 15000 },
    { id: '24h', label: '24 h', span: 86400, note: 'the last 24 hours', every: 60000 },
    { id: '7d', label: '7 d', span: 7 * 86400, note: 'the last 7 days', every: 300000 },
    { id: '30d', label: '30 d', span: 30 * 86400, note: 'the last 30 days', every: 900000 }
  ];
  /* One colour per app, the same in the line, the bars, the keys and the graphs. */
  var APPS = [
    { id: 'plex', name: 'Plex' },
    { id: 'nzbget', name: 'NZBGet' },
    { id: 'mediaman', name: 'mediaman' }
  ];
  var KIB = 1024;
  var GIB = KIB * KIB * KIB;

  var on = false; // the tab is on show
  var data = null; // the newest answer
  var partial = false; // it is only what was known without asking a source
  var failed = false;
  var signedOff = false; // signed out: nothing is asked again until the tab is opened anew
  var period = PERIODS[0];
  var SHOWS = [{ id: 'all', label: 'All' }, { id: 'needs', label: 'Needs you' }];
  var showing = 'all'; // which of Working on's lines are on show
  var hist = {}; // by period id: { now, points, since }
  var histFailed = {}; // by period id: the last ask for it failed
  var slideMs = EVERY; // how long a graph takes to slide on: the time between the last two answers
  var lastAnswer = 0;
  var timer = null;
  var histTimer = null;
  var gen = 0;
  var built = false;
  var N = {}; // the nodes that are filled on every answer
  var charts = {}; // by name
  var big = null; // the graph grown into the panel

  /* ── Small things ── */

  function reduce() { return core.reduceMotion(); }
  function add(node) {
    for (var i = 1; i < arguments.length; i++) if (arguments[i]) node.append(arguments[i]);
    return node;
  }
  function icon(name) { return MM.dom.icon(name); }
  function svg(tag, attrs) {
    var n = document.createElementNS(SVG, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    return n;
  }
  function known(v) { return typeof v === 'number' && isFinite(v); }
  var plural = core.plural;

  var rate = window.MM.dom.rate;
  function bytes(b) {
    if (!known(b)) return '—';
    var gb = b / KIB / KIB / KIB;
    if (gb >= 100) return Math.round(gb) + ' GB';
    if (gb >= 1) return gb.toFixed(1) + ' GB';
    return Math.round(b / KIB / KIB) + ' MB';
  }
  /* What is still to come, to the nearest GB: short enough for the queue's line. */
  function bytesWhole(b) {
    if (!known(b)) return '—';
    var gb = b / KIB / KIB / KIB;
    var mb = Math.round(b / KIB / KIB);
    return gb >= 1 || mb >= KIB ? Math.round(gb) + '\u00a0GB' : mb + '\u00a0MB';
  }
  /* A graph's scale, in the unit its steps were picked in: whole KB below 1 MB, MB, then GB. */
  function scaleRate(b) {
    var mb = b / KIB / KIB;
    if (mb >= 1000) return +(mb / KIB).toFixed(1) + '\u00a0GB/s';
    return mb < 1 ? Math.round(b / KIB) + '\u00a0KB/s' : +mb.toFixed(1) + '\u00a0MB/s';
  }
  /* "1 h 5 min", "2 h", "40 min", with no line break inside a figure. */
  function hoursMinutes(minutes) {
    if (minutes < 60) return minutes + '\u00a0min';
    var rest = minutes % 60;
    return Math.floor(minutes / 60) + '\u00a0h' + (rest ? ' ' + rest + '\u00a0min' : '');
  }
  function gbOnly(b) { return known(b) ? (b / KIB / KIB / KIB).toFixed(1) : '—'; }
  /* Under 1% to a tenth, so a busy app never reads as "0.0%"; from 1% whole. */
  function pct(n) {
    if (!known(n)) return '—';
    var tenth = Math.round(n * 10) / 10;
    if (n > 0 && tenth === 0) return '<0.1%';
    return n > 0 && tenth < 1 ? tenth.toFixed(1) + '%' : Math.round(n) + '%';
  }
  function mbps(b) { return Math.round(b * 8 / 1e6) + ' Mbps'; }

  function clock(at, withDay) {
    var d = new Date(at * 1000);
    var t = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return withDay ? shortDay(d) + ', ' + t : t;
  }
  /* The locale's own weekday, day and month, with day and month kept on one line. */
  function shortDay(d) {
    var parts = new Intl.DateTimeFormat([], { weekday: 'short', day: 'numeric', month: 'short' }).formatToParts(d);
    return parts.map(function (p, i) {
      var between = p.type === 'literal' && parts[i - 1] && parts[i + 1] &&
        ['day', 'month'].indexOf(parts[i - 1].type) >= 0 && ['day', 'month'].indexOf(parts[i + 1].type) >= 0;
      return between ? p.value.replace(/ /g, '\u00a0') : p.value;
    }).join('');
  }
  function clockSec(at) { return new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
  function ago(at, now) {
    var s = Math.max(0, now - at);
    if (s < 90) return 'just now';
    if (Math.round(s / 60) < 60) return Math.round(s / 60) + ' min ago';
    if (s < 86400 * 2) return plural(Math.round(s / 3600), 'hour') + ' ago';
    return plural(Math.round(s / 86400), 'day') + ' ago';
  }
  function whenLabel(at) {
    if (period.span <= 60) return clockSec(at);
    var today = new Date(at * 1000).toDateString() === new Date().toDateString();
    return clock(at, period.span > 86400 || !today);
  }

  /* ── Numbers that roll to their new value ── */

  /* One change of text per answer, eased in on the compositor from the side it moved from: a
     number counted frame by frame would lay the page out again on every frame. */
  function count(node, value, fmt) {
    var was = node._v;
    node._v = value;
    var text = fmt(value);
    if (node.textContent === text) return;
    node.textContent = text;
    if (!known(value) || !known(was) || reduce() || !on || !node.animate) return;
    if (node._roll) node._roll.cancel();
    var from = value > was ? ROLL_PX : -ROLL_PX;
    node._roll = node.animate([{ opacity: 0.25, transform: 'translateY(' + from + 'px)' }, { opacity: 1, transform: 'none' }], { duration: ROLL_MS, easing: EASE_OUT });
  }

  function lower(text) { return text.charAt(0).toLowerCase() + text.slice(1); }
  function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

  /* ── The figures of a point ── */

  /* The server's memory in bytes, when Docker tells it. Plex gives the memory in use,
     its own too, only as a share: without the size memory is shown in percent, and an app
     measured in bytes has no share of it. */
  function memTotal() { return data && known(data.mem_total) && data.mem_total > 0 ? data.mem_total : null; }
  function share(v) { var total = memTotal(); return !known(v) ? null : total ? v / 100 * total : v; }
  function memFmt() { return memTotal() ? bytes : pct; }

  function appsOf(p) { return (p && p.apps) || {}; }
  /* An app's CPU (i 0) or memory (i 1). */
  function app(p, id, i) {
    if (i === 1 && id === 'plex' && known(p.plex_mem_pct)) return share(p.plex_mem_pct);
    if (i === 1 && !memTotal()) return null;
    var a = appsOf(p)[id];
    return a && known(a[i]) ? a[i] : null;
  }
  /* The whole server's CPU in percent, or its memory. */
  function whole(p, i) { return i === 0 ? (known(p.cpu) ? p.cpu : null) : share(p.mem_pct); }
  function knownSum(p, i) { return APPS.reduce(function (s, a) { return s + (app(p, a.id, i) || 0); }, 0); }
  /* What the host does that no app named here does. */
  function elseOf(p, i) {
    var all = whole(p, i);
    return all !== null ? Math.max(0, all - knownSum(p, i)) : null;
  }

  /* ── Graphs ──
     A point is drawn once, at its own time, and stays as it was drawn: the paths are laid out
     from a fixed anchor time and the window slides over them by one transform. Only the scale
     of a rate redraws them, and then each point keeps its place in time. */

  function niceMax(v, steps) {
    for (var i = 0; i < steps.length; i++) if (v * 1.1 <= steps[i]) return steps[i];
    return steps[steps.length - 1] * Math.ceil(v * 1.1 / steps[steps.length - 1]);
  }
  var MB = KIB * KIB;
  // Steps under 1 MB are whole KB, and none is 1 MB: its half would read "512 KB/s". From
  // there on whole GB, or a half, so no scale reads "1000 MB/s".
  var RATE_STEPS = [500 / KIB, 2, 5, 10, 25, 50, 100, 150, 200, 250, 300, 400, 500, 750, KIB, 1.5 * KIB, 2 * KIB, 3 * KIB, 4 * KIB].map(function (x) { return x * MB; });
  // Whole steps, so the larger graph's four divisions read whole too.
  var CPU_STEPS = [20, 40, 60, 80, 100];
  var MEM_STEPS = [2, 4, 8, 16, 32, 64, 128, 256, 512, 1024].map(function (x) { return x * GIB; });
  var UP_STEPS = [50 / KIB, 100 / KIB, 250 / KIB, 500 / KIB, 1, 2, 5, 10, 25, 50, 100, 250, 500, 750, KIB, 2 * KIB].map(function (x) { return x * MB; });
  // How far apart time labels may be: the seconds of Live need more room than "14:00".
  var TICKS = [10, 15, 20, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 2 * 86400, 7 * 86400];
  var SPANS_KEPT = 2; // spans the paths run on from their anchor before they are laid out again

  /* The stretches a line is drawn through: it breaks where two points are further apart than
     *gap* seconds, or where *get* has no value. The points alone decide it, not the window. */
  function runsOf(pts, get, gap) {
    var out = [];
    var run = null;
    var last = null;
    pts.forEach(function (p) {
      var v = get(p);
      if (!known(v) || (last && p.at - last.at > gap)) run = null;
      if (known(v)) {
        if (!run) out.push(run = []);
        run.push(p);
      }
      last = p;
    });
    return out;
  }

  /* A path through each run; an area closes down to *base*. A line's run of one point is a
     ring with a smaller one inside it, which even the thinnest stroke fills in to a solid
     dot, and has no area. */
  function pathOf(runs, x, y, base) {
    return runs.map(function (run) {
      if (run.length === 1) {
        if (base) return '';
        var at = Number(x(run[0]));
        return 'M' + (at - 1).toFixed(1) + ' ' + y(run[0]) + 'a1 1 0 1 0 2 0a1 1 0 1 0 -2 0' +
          'M' + (at - 0.5).toFixed(1) + ' ' + y(run[0]) + 'a.5 .5 0 1 0 1 0a.5 .5 0 1 0 -1 0';
      }
      var d = 'M' + run.map(function (p) { return x(p) + ' ' + y(p); }).join('L');
      if (!base) return d;
      for (var k = run.length - 1; k >= 0; k--) d += 'L' + x(run[k]) + ' ' + base(run[k]);
      return d + 'Z';
    }).join('');
  }

  function zone(t) { return -new Date(t * 1000).getTimezoneOffset() * 60; }

  /* A time under a graph, on a boundary of its step: "14:00:20", "14:15", "Tue", "16 Nov". */
  function tickText(t, step, span) {
    var d = new Date(t * 1000);
    if (step < 60) return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    var midnight = (t + zone(t)) % 86400 === 0;
    if (step < 86400 && !midnight) return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    if (span <= 7 * 86400) return d.toLocaleDateString([], { weekday: 'short' });
    return d.toLocaleDateString([], { day: 'numeric', month: 'short' }).replace(/ /g, '\u00a0');
  }

  /* A graph: an SVG sized to its box, a time axis under it, and a crosshair that snaps to the
     nearest point under the pointer, a finger dragged along it or the arrow keys. */
  function Chart(name, kind, opts) {
    var self = this;
    this.name = name;
    this.kind = kind; // 'net' or 'stack'
    this.opts = opts || {};
    this.box = el('div', 'act-chart act-chart--' + kind + (this.opts.big ? ' act-chart--big' : ''));
    // The grid stands still; the paths slide in a box of their own, which the compositor moves.
    this.gridSvg = svg('svg', { class: 'act-svg', 'aria-hidden': 'true', focusable: 'false' });
    this.grid = svg('g', { class: 'act-grid' });
    this.gridSvg.append(this.grid);
    this.slide = el('div', 'act-slide');
    this.svg = svg('svg', { class: 'act-svg', 'aria-hidden': 'true', focusable: 'false' });
    this.g = svg('g', { class: 'act-g' });
    this.slide.append(this.svg);
    if (kind === 'net') {
      this.fill = 'act-fill-' + name;
      this.grad = svg('linearGradient', { id: this.fill, x1: 0, y1: 0, x2: 0, y2: 1, gradientUnits: 'userSpaceOnUse' });
      this.grad.append(svg('stop', { offset: 0, class: 'act-fill-top' }), svg('stop', { offset: 1, class: 'act-fill-end' }));
      this.svg.append(add(svg('defs'), this.grad));
      this.gDown = svg('g');
      this.gUp = svg('g');
      this.g.append(this.gUp, this.gDown);
    } else {
      this.gStack = svg('g');
      this.g.append(this.gStack);
    }
    this.paths = {};
    this.svg.append(this.g);
    this.over = el('div', 'act-over'); // slides with the graph, under the crosshair
    this.hair = el('div', 'act-hair');
    this.hair.hidden = true;
    this.dots = el('div', 'act-hair__dots');
    this.hair.append(this.dots);
    this.tip = el('div', 'act-tip');
    this.tip.hidden = true;
    add(this.over, this.hair, this.tip);
    this.empty = el('p', 'act-chart__empty');
    this.empty.hidden = true;
    add(this.box, this.gridSvg, this.slide, this.over, this.empty);
    this.axis = el('div', 'act-x');
    this.axis.setAttribute('aria-hidden', 'true');
    this.track = el('div', 'act-x__track');
    this.axis.append(this.track);
    this.m = null;
    this.w = 0;
    this.h = 0;
    this.anchor = null; // the time at x 0 of the paths
    this.end = 0; // the time at the right edge, once the slide has ended
    this.run = null; // the slide under way: { from, t0, ms }
    this.moves = [];
    this.scrubAt = null;
    var down = null;
    this.box.addEventListener('pointermove', function (e) {
      if (down && Math.abs(e.clientX - down.x) > 6) down.moved = true;
      if (e.pointerType === 'mouse' || down) self.point(e.clientX);
    });
    this.box.addEventListener('pointerdown', function (e) {
      down = { x: e.clientX, moved: false };
      if (e.pointerType !== 'mouse') self.point(e.clientX);
    });
    function up(e) {
      var was = down;
      down = null;
      if (e.type === 'pointerup' && was && !was.moved && self.opts.onTap) self.opts.onTap();
      if (e.pointerType !== 'mouse' || e.type === 'pointerleave') self.point(null);
    }
    this.box.addEventListener('pointerup', up);
    this.box.addEventListener('pointercancel', up);
    this.box.addEventListener('pointerleave', function (e) { if (e.pointerType === 'mouse') { down = null; self.point(null); } });
  }

  Chart.prototype.size = function () {
    var w = this.box.clientWidth;
    var h = this.box.clientHeight;
    if (w === this.w && h === this.h) return false;
    this.w = w;
    this.h = h;
    this.svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    this.gridSvg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    return true;
  };

  Chart.prototype.path = function (key, parent, cls) {
    if (!this.paths[key]) parent.append(this.paths[key] = svg('path', { class: cls }));
    return this.paths[key];
  };

  /* *m*: { pid, span, end, pts, gap, ... } from netModel() or stackModel(). */
  Chart.prototype.draw = function (m) {
    var resized = this.size();
    var w = this.w;
    var h = this.h;
    var was = this.m;
    this.m = m;
    if (!w || !h) return;
    // The first graph with points after none is drawn as it is, at its own scale: from an
    // empty one there is nothing to slide or stretch.
    var first = m.pts.length > 0 && !this.had;
    var fresh = resized || this.anchor === null || !was || was.pid !== m.pid || m.end < this.end || first;
    var fade = m.pts.length > 0 && (first || was.pid !== m.pid);
    this.had = m.pts.length > 0;
    // Paths far from their anchor are laid out again from where the window is: the same
    // place on screen, so the slide goes on through it.
    var moved = !fresh && m.end - this.anchor > m.span * SPANS_KEPT;
    if (fresh) {
      this.anchor = m.end - m.span;
      this.k = w / m.span;
      this.end = m.end;
      this.stop();
    } else if (moved) {
      this.anchor = this.end - m.span;
    }
    var anchor = this.anchor;
    var k = this.k;
    var x = function (p) { return ((p.at - anchor) * k).toFixed(1); };
    var done = m.pts;
    var lines;
    if (this.kind === 'net') {
      var mid = Math.round(h * 0.69);
      var top = 6;
      var room = mid - top;
      var below = h - mid - 5;
      var yDown = function (p) { return (mid - Math.min(1, p.down / m.max) * room).toFixed(1); };
      var yUp = function (p) { return (mid + 1 + Math.min(1, p.up / m.upMax) * below).toFixed(1); };
      var downRuns = runsOf(done, downOf, m.gap);
      var upRuns = runsOf(done, upOf, m.gap);
      this.path('areaUp', this.gUp, 'act-area act-area--up').setAttribute('d', pathOf(upRuns, x, yUp, function () { return mid + 1; }));
      this.path('lnUp', this.gUp, 'act-ln act-ln--up').setAttribute('d', pathOf(upRuns, x, yUp));
      this.path('areaDown', this.gDown, 'act-area act-area--down').setAttribute('d', pathOf(downRuns, x, yDown, function () { return mid; }));
      this.paths.areaDown.setAttribute('fill', 'url(#' + this.fill + ')');
      this.path('lnDown', this.gDown, 'act-ln act-ln--down').setAttribute('d', pathOf(downRuns, x, yDown));
      if (!fresh) {
        this.rescale(this.gDown, this.max, m.max, mid);
        this.rescale(this.gUp, this.upMax, m.upMax, mid + 1);
      }
      this.max = m.max;
      this.upMax = m.upMax;
      this.marks = [{ cls: 'is-down', get: function (p) { return p.down; }, y: yDown }, { cls: 'is-up', get: function (p) { return p.up; }, y: yUp }];
      lines = [[top, ''], [top + room / 2, ''], [mid + 0.5, 'act-base'], [mid + 1 + below, '']];
      this.grad.setAttribute('y1', top);
      this.grad.setAttribute('y2', mid);
    } else {
      var head = 3;
      var y = function (v) { return (h - Math.min(1, Math.max(0, v) / m.max) * (h - head)).toFixed(1); };
      var self = this;
      m.layers.forEach(function (layer, j) {
        var lo = function (p) {
          var s = 0;
          for (var q = 0; q < j; q++) s += m.layers[q].get(p) || 0;
          return s;
        };
        self.path(layer.id, self.gStack, 'act-stack ' + layer.cls).setAttribute('d',
          pathOf(runsOf(done, layer.get, m.gap), x, function (p) { return y(lo(p) + layer.get(p)); }, function (p) { return y(lo(p)); }));
      });
      var yTotal = function (p) { return y(m.total(p)); };
      this.path('total', this.gStack, 'act-ln act-ln--total').setAttribute('d', pathOf(runsOf(done, m.total, m.gap), x, yTotal));
      if (!fresh) this.rescale(this.gStack, this.max, m.max, h);
      this.max = m.max;
      this.marks = [{ cls: '', get: m.total, y: yTotal }];
      var parts = this.opts.big ? 4 : 2;
      lines = [];
      for (var i = 0; i <= parts; i++) lines.push([head + (h - head) * i / parts - (i === parts ? 0.5 : 0), i === parts ? 'act-base' : '']);
    }
    this.lines = lines.map(function (l) { return l[0]; });
    if (resized) {
      this.grid.textContent = '';
      var g = this.grid;
      lines.forEach(function (l) { g.append(svg('line', { class: l[1], x1: 0, x2: w, y1: l[0], y2: l[0] })); });
    }
    if (fresh) this.place();
    else if (moved && m.end === this.end) { this.stop(); this.place(); }
    else this.slideTo(m.end);
    this.ticks(fresh || moved);
    if (fade && !reduce() && this.slide.animate) {
      [this.slide, this.track].forEach(function (n) { n.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' }); });
    }
    var at = this.scrubAt;
    var still = at !== null && this.seen().filter(function (p) { return p.at === at; })[0];
    if (still) this.show(still);
    else if (at !== null) this.point(null);
  };

  /* A new scale: what was drawn at the old one is stretched to the new, once. */
  Chart.prototype.rescale = function (g, was, now, base) {
    if (!was || was === now || reduce() || !g.animate) return;
    var s = now / was;
    g.animate([{ transform: 'matrix(1,0,0,' + s + ',0,' + (base * (1 - s)).toFixed(1) + ')' }, { transform: 'none' }],
      { duration: s > 1 ? 320 : 700, easing: s > 1 ? 'cubic-bezier(.2,.8,.2,1)' : 'cubic-bezier(.4,0,.2,1)' });
  };

  /* Where the window's right edge is on screen now, part way through a slide. */
  Chart.prototype.shownEnd = function () {
    var r = this.run;
    if (!r) return this.end;
    var f = Math.max(0, Math.min(1, (performance.now() - r.t0) / r.ms));
    return r.from + (this.end - r.from) * f;
  };

  Chart.prototype.offset = function () { return -(this.end - this.m.span - this.anchor) * this.k; };

  Chart.prototype.place = function () {
    var t = 'translateX(' + this.offset().toFixed(1) + 'px)';
    this.slide.style.transform = t;
    this.track.style.transform = t;
  };

  Chart.prototype.stop = function () {
    this.moves.forEach(function (a) { if (a && a.cancel) a.cancel(); });
    this.moves = [];
    this.run = null;
    this.shift = 0;
  };

  /* Slide the window on to *end* over the time to the next answer; with less motion it steps. */
  Chart.prototype.slideTo = function (end) {
    if (end === this.end) return;
    var from = this.shownEnd();
    this.stop();
    this.end = end;
    this.place();
    if (reduce() || !this.slide.animate) return;
    var shift = (end - from) * this.k;
    this.shift = shift;
    var base = this.offset();
    var o = { duration: slideMs, easing: 'linear' };
    var kf = function (b) { return [{ transform: 'translateX(' + (b + shift).toFixed(1) + 'px)' }, { transform: 'translateX(' + b.toFixed(1) + 'px)' }]; };
    this.run = { from: from, t0: performance.now(), ms: slideMs };
    this.moves = [this.slide.animate(kf(base), o), this.track.animate(kf(base), o), this.over.animate(kf(0), o)];
  };

  /* The time labels, laid out from the same anchor as the paths, so they slide with them. */
  Chart.prototype.ticks = function (fresh) {
    var m = this.m;
    var k = this.k;
    var room = m.span <= 60 ? 96 : 72;
    var step = TICKS.filter(function (s) { return s * k >= room; })[0] || TICKS[TICKS.length - 1];
    var from = this.end - m.span - step;
    var first = Math.ceil((from + zone(from)) / step) * step - zone(from);
    if (fresh || this.tickStep !== step) { this.track.textContent = ''; this.tickAt = {}; this.tickStep = step; }
    var keep = {};
    var made = [];
    for (var t = first; t <= this.end + step; t += step) {
      // A clock change moves a boundary of hours or days by its hour; quarter hours stay put.
      var at = step >= 3600 ? t - (zone(t) - zone(first)) : t;
      keep[at] = true;
      if (this.tickAt[at]) continue;
      var s = el('span', 'act-x__t', tickText(at, step, m.span));
      s.style.left = ((at - this.anchor) * k).toFixed(1) + 'px';
      // Measuring gives it a first look; with its fade on, one born outside would fade out from full.
      s.style.transition = 'none';
      this.track.append(s);
      this.tickAt[at] = s;
      made.push(s);
    }
    // Each label's width is read once, all together, after the new ones are in.
    made.forEach(function (n) { n._w = n.offsetWidth; });
    var all = this.tickAt;
    var anchor = this.anchor;
    var off = this.offset();
    var w = this.w;
    var shift = this.shift || 0;
    Object.keys(all).forEach(function (key) {
      var n = all[key];
      if (!keep[key]) { n.remove(); delete all[key]; return; }
      // Shown only if it is whole inside the graph from where this slide starts to its end.
      var x = (key - anchor) * k + off;
      n.classList.toggle('is-out', x - n._w / 2 < 0 || x + shift + n._w / 2 > w);
    });
    // Each new label's look is settled before its fade is put back, so it never fades from full.
    made.forEach(function (n) { void getComputedStyle(n).opacity; n.style.transition = ''; });
  };

  /* The points inside the window. */
  Chart.prototype.seen = function () {
    var m = this.m;
    if (!m) return [];
    var start = this.end - m.span;
    var end = this.end;
    return m.pts.filter(function (p) { return p.at >= start && p.at <= end; });
  };

  Chart.prototype.point = function (clientX) {
    var seen = this.seen();
    if (clientX === null || !this.w || !seen.length) {
      this.scrubAt = null;
      this.hair.hidden = true;
      this.tip.hidden = true;
      this.box.classList.remove('is-scrub');
      return;
    }
    var t = this.shownEnd() - this.m.span + (clientX - this.box.getBoundingClientRect().left) / this.k;
    var best = seen[0];
    seen.forEach(function (p) { if (Math.abs(p.at - t) < Math.abs(best.at - t)) best = p; });
    this.show(best);
  };

  Chart.prototype.step = function (by) {
    var seen = this.seen();
    if (!seen.length) return;
    var at = this.scrubAt;
    var i = -1;
    seen.forEach(function (p, j) { if (p.at === at) i = j; });
    i = i < 0 ? seen.length - 1 : Math.max(0, Math.min(seen.length - 1, i + by));
    this.show(seen[i]);
  };

  Chart.prototype.edge = function (last) {
    var seen = this.seen();
    if (seen.length) this.show(seen[last ? seen.length - 1 : 0]);
  };

  Chart.prototype.show = function (p) {
    var m = this.m;
    this.scrubAt = p.at;
    var x = (p.at - (this.end - m.span)) * this.k;
    var lines = this.opts.tip(m, p);
    this.box.classList.add('is-scrub');
    this.hair.hidden = false;
    this.hair.style.transform = 'translateX(' + x.toFixed(1) + 'px)';
    this.dots.textContent = '';
    var self = this;
    this.marks.forEach(function (mark) {
      if (!known(mark.get(p))) return;
      var d = el('span', 'act-hair__dot' + (mark.cls ? ' ' + mark.cls : ''));
      d.style.transform = 'translateY(' + mark.y(p) + 'px)';
      self.dots.append(d);
    });
    this.tip.textContent = '';
    add(this.tip, el('b', 'act-tip__when', lines.when));
    lines.rows.forEach(function (row) {
      var line = el('span', 'act-tip__row ' + (row.cls || ''));
      add(line, el('span', 'space-dot'), el('span', 'act-tip__name', row.name), el('span', 'act-tip__v', row.value));
      self.tip.append(line);
    });
    this.tip.hidden = false;
    var tw = this.tip.offsetWidth;
    var left = x + 12 + tw > this.w ? x - 12 - tw : x + 12;
    this.tip.style.transform = 'translateX(' + Math.max(0, left).toFixed(1) + 'px)';
    // A card taller than its graph hangs below it: it moves up only as far as the visible pane needs.
    var pane = this.box.closest('.space-pane');
    var pr = pane ? pane.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
    var top = this.box.getBoundingClientRect().top;
    var room = Math.min(pr.bottom, window.innerHeight) - 6 - this.tip.offsetHeight - top;
    var base = this.opts.big ? 8 : 6;
    this.tip.style.top = Math.max(Math.max(pr.top, 0) + 6 - top, Math.min(base, room)).toFixed(1) + 'px';
    if (this.opts.said) this.opts.said(lines);
  };

  /* What a graph says over its box: loading, nothing yet, or how far back it reaches. */
  Chart.prototype.note = function (text, aside) {
    this.empty.hidden = !text;
    setText(this.empty, text || '');
    this.empty.classList.toggle('is-aside', !!aside);
  };

  /* ── What each graph draws, for the period on show ── */

  function points() {
    if (period.id === 'live') return data ? data.live : [];
    return hist[period.id] ? hist[period.id].points : [];
  }

  /* How far apart two points may be and still be joined: a missing reading breaks the line. */
  function gapOf(pts) {
    // Live's minute starts with the history's readings, 15 s apart, before its own 2 s ones.
    if (period.id === 'live') return 20;
    var h = hist[period.id];
    if (h && known(h.step) && h.step > 0) return h.step * 1.5;
    var dts = [];
    for (var i = 1; i < pts.length; i++) dts.push(pts[i].at - pts[i - 1].at);
    dts.sort(function (a, b) { return a - b; });
    return dts.length ? dts[dts.length >> 1] * 2.5 : period.span;
  }

  function windowEnd() { return data && known(data.at) ? data.at : Date.now() / 1000; }

  function model() {
    // A bucket still filling is left out: what is drawn never changes, and the figures of
    // now come from the newest reading.
    var pts = points().filter(function (p) { return !p.partial; });
    var end = windowEnd();
    var start = end - period.span;
    return { pid: period.id, span: period.span, end: end, pts: pts, gap: gapOf(pts),
      seen: pts.filter(function (p) { return p.at >= start && p.at <= end; }) };
  }

  function highest(pts, get) {
    var best = null;
    pts.forEach(function (p) { var v = get(p); if (known(v) && (!best || v > get(best))) best = p; });
    return best;
  }

  function downOf(p) { return p.down; }
  function upOf(p) { return p.up; }

  /* The scale is the peak in the window, rounded up: it shrinks only once that peak has gone. */
  function netModel() {
    var m = model();
    var hiDown = highest(m.seen, downOf);
    var hiUp = highest(m.seen, upOf);
    m.max = niceMax(hiDown ? hiDown.down : 0, RATE_STEPS);
    m.upMax = niceMax(hiUp ? hiUp.up : 0, UP_STEPS);
    m.upKnown = !!hiUp;
    m.net = true;
    return m;
  }

  /* CPU (i 0) or memory (i 1), stacked by app with what else runs on top. */
  function stackModel(i) {
    var m = model();
    m.i = i;
    m.layers = APPS.map(function (a) {
      return { id: a.id, cls: 'act-c--' + a.id, get: function (p) { return app(p, a.id, i); } };
    }).concat([{ id: 'else', cls: 'act-c--other', get: function (p) { return elseOf(p, i); } }]);
    m.total = function (p) { return whole(p, i); };
    // The scale is the peak in the window, rounded up and held under what there is, so a quiet
    // server is not drawn as a line on the floor.
    var hi = highest(m.seen, m.total);
    var peak = hi ? m.total(hi) : 0;
    var cap = i === 0 ? 100 : memTotal();
    var nice = niceMax(peak, i === 1 && cap ? MEM_STEPS : CPU_STEPS);
    m.max = cap ? Math.min(cap, nice) : nice;
    return m;
  }

  function modelOf(name) {
    if (name.indexOf('net') === 0) return netModel();
    return stackModel(name.indexOf('cpu') === 0 ? 0 : 1);
  }

  function netTip(m, p) {
    return {
      when: whenLabel(p.at),
      rows: [
        { cls: 'act-c--dl', name: 'Down', value: rate(p.down) },
        { cls: 'act-c--up', name: 'Up', value: rate(p.up) }
      ]
    };
  }

  function stackTip(m, p) {
    var fmt = m.i === 0 ? pct : memFmt();
    var rows = [{ cls: 'act-c--total', name: m.i === 0 ? 'All of the CPU' : 'All in use', value: fmt(m.total(p)) }];
    m.layers.forEach(function (layer) {
      var v = layer.get(p);
      if (!known(v)) return;
      var a = APPS.filter(function (x) { return x.id === layer.id; })[0];
      rows.push({ cls: layer.cls, name: a ? a.name : 'Everything else', value: fmt(v) });
    });
    return { when: whenLabel(p.at), rows: rows };
  }

  /* A graph in a sentence, for a screen reader: where it is now and its peak. */
  function summary(m) {
    var net = !!m.net;
    var get = net ? downOf : m.total;
    var fmt = net ? rate : m.i === 0 ? pct : memFmt();
    var last = null;
    m.seen.forEach(function (p) { if (known(get(p))) last = p; });
    if (!last) return 'Nothing recorded yet.';
    var hi = highest(m.seen, get);
    var text = (net ? 'Down ' : '') + 'now ' + fmt(get(last)) + ', at most ' + fmt(get(hi)) + ' at ' + whenLabel(hi.at) + '.';
    if (net && known(last.up)) text += ' Up now ' + rate(last.up) + '.';
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  /* ── Drawing the tab ── */

  function heading(text, note) {
    var h = el('h3', 'space-sub act-h');
    var n = el('span', 'act-h__note', note || '');
    add(h, el('span', 'act-h__name', text), n);
    return { node: h, note: n };
  }

  function tile(name) {
    var t = el('div', 'act-tile');
    var n = el('span', 'act-tile__n');
    var s = el('small', 'act-tile__sub');
    add(t, el('span', 'act-tile__name', name), n, s);
    return { node: t, n: n, sub: s };
  }

  function periodControl() {
    var box = el('div', 'act-periods');
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-label', 'Period');
    var ink = el('span', 'act-periods__ink');
    ink.setAttribute('aria-hidden', 'true');
    box.append(ink);
    PERIODS.forEach(function (p) {
      var b = el('button', 'act-period', p.label);
      b.type = 'button';
      b.setAttribute('role', 'radio');
      b.setAttribute('data-period', p.id);
      b.setAttribute('aria-label', p.id === 'live' ? 'Live, the last minute' : p.note.replace(/^the last/, 'The last'));
      box.append(b);
    });
    box.addEventListener('click', function (e) {
      var b = e.target.closest('[data-period]');
      if (b) choose(b.getAttribute('data-period'));
    });
    box.addEventListener('keydown', function (e) {
      var i = PERIODS.indexOf(period);
      var to = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? i + 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? i - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? PERIODS.length - 1 : null;
      if (to === null) return;
      e.preventDefault();
      var p = PERIODS[(to + PERIODS.length) % PERIODS.length];
      choose(p.id);
      box.querySelector('[data-period="' + p.id + '"]').focus({ preventScroll: true });
    });
    return box;
  }

  function paintPeriods(move) {
    toArray(document.querySelectorAll('.act-periods')).forEach(function (box) {
      var picked = null;
      toArray(box.querySelectorAll('[data-period]')).forEach(function (b) {
        var yes = b.getAttribute('data-period') === period.id;
        b.setAttribute('aria-checked', yes ? 'true' : 'false');
        b.tabIndex = yes ? 0 : -1;
        if (yes) picked = b;
      });
      slideInk(box, picked, move);
    });
  }

  function slideInk(box, picked, move) {
    var ink = box.querySelector('.act-periods__ink');
    if (!picked || !picked.offsetWidth) return;
    var to = 'translateX(' + picked.offsetLeft + 'px) scaleX(' + picked.offsetWidth / 100 + ')';
    var was = ink.style.transform;
    ink.style.transform = to;
    if (move && was && was !== to && ink.animate && !reduce()) {
      ink.animate([{ transform: was }, { transform: to }], { duration: 260, easing: 'cubic-bezier(.32,.72,0,1)' });
    }
  }

  /* All of Working on, or only what needs an admin's hand: the period's control, by the same look. */
  function showControl() {
    var box = el('div', 'act-periods act-shows');
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-label', 'Show');
    var ink = el('span', 'act-periods__ink');
    ink.setAttribute('aria-hidden', 'true');
    box.append(ink);
    SHOWS.forEach(function (sh) {
      var b = el('button', 'act-period', sh.label);
      b.type = 'button';
      b.setAttribute('role', 'radio');
      b.setAttribute('data-show', sh.id);
      box.append(b);
    });
    function pick(id, focus) {
      if (id === showing) return;
      showing = id;
      paintShows(true);
      if (focus) box.querySelector('[data-show="' + id + '"]').focus({ preventScroll: true });
      if (data) paintWork(data);
    }
    box.addEventListener('click', function (e) {
      var b = e.target.closest('[data-show]');
      if (b) pick(b.getAttribute('data-show'));
    });
    box.addEventListener('keydown', function (e) {
      var arrows = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1, Home: 0, End: 0 };
      if (!(e.key in arrows)) return;
      e.preventDefault();
      var i = SHOWS.findIndex(function (sh) { return sh.id === showing; });
      var to = e.key === 'Home' ? 0 : e.key === 'End' ? SHOWS.length - 1 : (i + arrows[e.key] + SHOWS.length) % SHOWS.length;
      pick(SHOWS[to].id, true);
    });
    return box;
  }

  function paintShows(move) {
    var box = N.shows;
    if (!box) return;
    var picked = null;
    toArray(box.querySelectorAll('[data-show]')).forEach(function (b) {
      var yes = b.getAttribute('data-show') === showing;
      b.setAttribute('aria-checked', yes ? 'true' : 'false');
      b.tabIndex = yes ? 0 : -1;
      if (yes) picked = b;
    });
    slideInk(box, picked, move);
  }

  /* The arrow keys move the crosshair from point to point (by ten with Shift), Home and End
     to either end. */
  function readByKeys(chart, e) {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') chart.step((e.key === 'ArrowLeft' ? -1 : 1) * (e.shiftKey ? 10 : 1));
    else if (e.key === 'Home' || e.key === 'End') chart.edge(e.key === 'End');
    else return false;
    e.preventDefault();
    return true;
  }

  /* A graph that grows when it is pressed, or by Enter. */
  function expandable(chart, label) {
    var wrap = el('div', 'act-grow');
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'button');
    wrap.setAttribute('aria-label', label + ', ' + period.note + '. Show larger');
    var hint = el('span', 'act-grow__hint');
    hint.setAttribute('aria-hidden', 'true');
    hint.append(icon('i-expand'));
    add(wrap, chart.box, chart.axis, hint);
    chart.opts.onTap = function () { grow(chart.name); };
    wrap.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); grow(chart.name); }
      else readByKeys(chart, e);
    });
    wrap.addEventListener('focus', function () { if (wrap.matches(':focus-visible')) chart.step(0); });
    wrap.addEventListener('blur', function () { chart.point(null); });
    wrap._label = label;
    return wrap;
  }

  function row(cls, name) {
    var li = el('li', 'act-row ' + cls);
    var dot = el('span', 'space-dot');
    dot.setAttribute('aria-hidden', 'true');
    var text = el('span', 'act-row__text');
    var b = el('b', '', name);
    var sub = el('small', 'act-row__sub');
    add(text, b, sub);
    var val = el('span', 'act-row__val');
    var subs = el('ul', 'act-subs');
    add(li, dot, text, val, subs);
    return { node: li, sub: sub, val: val, subs: subs };
  }

  function resCard(name, i) {
    var card = el('div', 'act-res');
    var head = el('div', 'act-res__head');
    var n = el('span', 'act-res__n');
    var fig = el('span', 'act-res__fig');
    var of = el('small', 'act-res__of');
    add(n, fig, of);
    add(head, el('span', 'act-res__name', name), n);
    var chart = new Chart(i === 0 ? 'cpu' : 'mem', 'stack', { tip: stackTip, said: say });
    chart.top = el('span', 'act-scale act-scale--top');
    chart.box.append(chart.top);
    var grow0 = expandable(chart, name + ' by app');
    var bar = el('div', 'act-bar');
    bar.setAttribute('aria-hidden', 'true');
    var keys = el('ul', 'act-keys');
    add(card, head, grow0, bar, keys);
    charts[chart.name] = chart;
    return { node: card, fig: fig, of: of, bar: bar, keys: keys, grow: grow0 };
  }

  function build() {
    // A Try again that did its work goes with its notice; the focus goes to the tab.
    var held = pane.contains(document.activeElement);
    pane.textContent = '';
    if (held) document.getElementById('space-tab-activity').focus({ preventScroll: true });
    pane.classList.add('act-pane');
    var body = el('div', 'act-body');
    N.say = el('p', 'act-say');
    N.say.setAttribute('aria-live', 'polite');
    var tiles = el('div', 'act-tiles');
    N.tDown = tile('Network down');
    N.tCpu = tile('CPU');
    N.tMem = tile('Memory');
    add(tiles, N.tDown.node, N.tCpu.node, N.tMem.node);
    N.periods = periodControl();

    var net = heading('Network', period.note);
    N.netNote = net.note;
    var netChart = new Chart('net', 'net', { tip: netTip, said: say });
    charts.net = netChart;
    var netBox = el('div', 'act-net');
    N.netMax = el('span', 'act-scale act-scale--top');
    N.upMax = el('span', 'act-scale act-scale--up');
    var legend = el('ul', 'act-legend');
    N.kDown = el('span', 'act-legend__v');
    N.kUp = el('span', 'act-legend__v');
    add(legend, add(el('li', 'act-k act-k--down'), el('span', 'act-legend__name', 'Down'), N.kDown),
      add(el('li', 'act-k act-k--up'), el('span', 'act-legend__name', 'Up'), N.kUp));
    N.netGrow = expandable(netChart, 'Network');
    add(netChart.box, N.netMax, N.upMax);
    add(netBox, N.netGrow, legend);

    var rows = el('ul', 'act-rows');
    rows.setAttribute('aria-label', 'What’s using the network');
    N.rDl = row('act-c--dl', 'Downloads');
    N.rWatch = row('act-c--plex', 'Watching');
    N.rMm = row('act-c--mediaman', 'mediaman');
    add(rows, N.rDl.node, N.rWatch.node, N.rMm.node);

    var res = heading('CPU and memory', '');
    N.resNote = res.note;
    N.resSay = el('p', 'act-quiet');
    N.cpu = resCard('CPU', 0);
    N.mem = resCard('Memory', 1);

    var work = heading('Working on', '');
    N.shows = showControl();
    N.works = el('ul', 'act-works');
    N.works.setAttribute('aria-live', 'polite');

    var parts = [N.say, tiles, N.periods, net.node, netBox, rows, res.node, N.resSay, N.cpu.node, N.mem.node, work.node, N.shows, N.works];
    parts.forEach(function (p, i) { p.style.setProperty('--i', Math.min(i, 8)); body.append(p); });
    pane.append(body);
    N.body = body;
    built = true;
    if (!reduce()) body.classList.add('is-arriving');
    setTimeout(function () { body.classList.remove('is-arriving'); }, 900);
  }

  /* The words of the line at the top. */
  function sayLine(d) {
    var s = d.sources;
    var watching = d.sessions.length;
    var people = watching === 1 ? '1 person is watching' : watching + ' people are watching';
    var dl = d.downloads && d.downloads.rate > 0;
    if (s.nzbget === 'wait' || s.plex === 'wait') return { text: 'Asking the server…' };
    if (s.nzbget === 'down') return { warn: true, text: 'NZBGet isn’t answering, so downloads aren’t counted.' + (s.plex === 'ok' ? ' ' + (watching ? people : 'Nobody is watching') + '.' : '') };
    if (s.plex === 'down') return { warn: true, text: 'Plex isn’t answering, so watching and the server’s CPU aren’t counted.' + (dl ? ' Downloads are running.' : '') };
    if (dl && watching) return { text: 'Downloading, and ' + people + '.' };
    if (dl) return { text: 'Downloading. Nobody is watching.' };
    if (watching) return { text: people.charAt(0).toUpperCase() + people.slice(1) + '.' };
    return { text: 'All quiet: nothing downloading, nobody watching.' };
  }

  function sub(o) {
    var li = el('li', 'act-sub' + (o.icon ? ' has-icon' : ''));
    if (o.icon) { var ic = el('span', 'act-sub__ic'); ic.append(icon(o.icon)); li.append(ic); }
    var text = el('span', 'act-sub__text');
    var name = el('span', 'act-sub__name');
    name.append(el('span', 'act-sub__title', o.name));
    if (o.tag) name.append(el('span', 'act-tag' + (o.away ? ' act-tag--away' : ''), o.tag));
    add(text, name, el('small', '', o.sub));
    var val = el('span', 'act-sub__val' + (o.valCls ? ' ' + o.valCls : ''));
    add(li, text, val);
    if (o.bar !== undefined) {
      var line = el('span', 'act-line');
      line.setAttribute('aria-hidden', 'true');
      var fill = el('span', 'act-line__fill');
      fill.style.setProperty('--w', o.bar);
      line.append(fill);
      li.append(line);
    }
    return { node: li, val: val };
  }

  /* Rows under a row, kept by key so what stays counts on rather than being drawn again. */
  function fillSubs(list, items) {
    var keep = {};
    toArray(list.children).forEach(function (li) { keep[li._key] = li; });
    var frag = [];
    items.forEach(function (it) {
      var made = sub(it);
      var old = keep[it.key];
      if (old) {
        old.replaceChildren.apply(old, toArray(made.node.childNodes));
        old.className = made.node.className;
        made.node = old;
        made.val = old.querySelector('.act-sub__val');
        made.val._v = old._v;
      } else {
        made.node._key = it.key;
        if (built && N.body && !reduce()) made.node.classList.add('is-new');
      }
      if (it.num !== undefined) { made.val._v = made.node._v; count(made.val, it.num, it.fmt); made.node._v = it.num; } else made.val.textContent = it.val || '';
      frag.push(made.node);
    });
    list.replaceChildren.apply(list, frag);
  }

  var KIND_ICON = { tv: 'i-tv', phone: 'i-phone', tablet: 'i-tablet', web: 'i-laptop', computer: 'i-desktop' };
  var STATE_WORD = { downloading: 'Downloading', queued: 'Queued', paused: 'Paused', repairing: 'Repairing', unpacking: 'Unpacking', finishing: 'Finishing' };

  /* Nothing once nothing is left: a finished download is not "a minute" away. */
  function minutesLeft(left, speed) {
    if (!(speed > 0) || !(left > 0)) return '';
    var s = left / speed;
    if (s < 90) return 'a minute left';
    return hoursMinutes(Math.round(s / 60)) + ' left';
  }

  function paintRows(d) {
    var s = d.sources;
    var p = d.point;
    // Downloads
    var dl = N.rDl;
    dl.node.classList.toggle('act-row--warn', s.nzbget === 'down');
    dl.node.classList.toggle('act-row--off', s.nzbget === 'off');
    if (s.nzbget === 'down') {
      dl.sub.replaceChildren(icon('i-triangle-exclamation'), document.createTextNode('NZBGet isn’t answering. Speeds will show when it’s back.'));
      dl.val.textContent = '';
      dl.val._v = null;
      fillSubs(dl.subs, []);
    } else if (s.nzbget === 'off' || s.nzbget === 'wait') {
      setText(dl.sub, s.nzbget === 'off' ? 'NZBGet isn’t set up' : 'Asking NZBGet…');
      dl.val.textContent = '';
      fillSubs(dl.subs, []);
    } else {
      var q = d.downloads;
      setText(dl.sub, q.count ? 'NZBGet\u00a0·\u00a0' + q.count + ' in the queue\u00a0·\u00a0' + bytesWhole(q.left) + ' to go' : 'NZBGet\u00a0·\u00a0Queue empty');
      count(dl.val, q.rate, rate);
      fillSubs(dl.subs, q.items.map(function (it) {
        var o = { key: 'dl' + it.title, name: it.title };
        var share = it.size > 0 ? it.done / it.size : 0;
        if (it.state === 'downloading') {
          o.sub = bytes(it.done) + ' of ' + bytes(it.size) + (minutesLeft(it.size - it.done, q.rate) ? '\u00a0·\u00a0' + minutesLeft(it.size - it.done, q.rate) : '');
          o.num = share * 100;
          o.fmt = function (v) { return Math.round(v) + '%'; };
          o.valCls = 'is-num';
          o.bar = share;
        } else if (it.state === 'queued' || it.state === 'paused') {
          o.sub = (it.state === 'paused' ? 'Paused' : 'Next in the queue') + '\u00a0·\u00a0' + bytes(it.size);
          o.val = STATE_WORD[it.state];
        } else {
          o.sub = bytes(it.size) + '\u00a0·\u00a0imported once it’s done';
          o.val = STATE_WORD[it.state];
        }
        return o;
      }));
    }
    // Watching
    var w = N.rWatch;
    w.node.classList.toggle('act-row--warn', s.plex === 'down');
    w.node.classList.toggle('act-row--off', s.plex === 'off');
    if (s.plex === 'down') {
      w.sub.replaceChildren(icon('i-triangle-exclamation'), document.createTextNode('Plex isn’t answering. Who’s watching will show when it’s back.'));
      w.val.textContent = '';
      w.val._v = null;
      fillSubs(w.subs, []);
    } else if (s.plex === 'off' || s.plex === 'wait') {
      setText(w.sub, s.plex === 'off' ? 'Plex isn’t set up' : 'Asking Plex…');
      w.val.textContent = '';
      fillSubs(w.subs, []);
    } else {
      var n = d.sessions.length;
      setText(w.sub, n ? plural(n, 'person', 'people') + ' watching' : 'Nobody watching');
      count(w.val, p.watch || 0, rate);
      fillSubs(w.subs, d.sessions.map(function (st, i) {
        return {
          key: 'w' + st.user + st.device + i,
          icon: KIND_ICON[st.kind] || 'i-tv',
          name: st.own ? 'mediaman player' : st.user + '\u00a0·\u00a0' + st.device,
          tag: st.local ? 'Home' : 'Away',
          away: !st.local,
          sub: st.own ? st.title : st.title + '\u00a0·\u00a0' + (st.transcode ? 'Transcoding' : 'Direct play') + '\u00a0·\u00a0' + mbps(st.rate),
          num: st.own ? undefined : st.rate,
          fmt: rate
        };
      }));
    }
    // mediaman
    var mm = N.rMm;
    var busy = d.work.scanning || (d.work.ai && d.work.ai.running);
    setText(mm.sub, d.work.scanning ? 'Scanning the library' : busy ? 'Asking the AI' : 'Posters, searches and this page');
    if (known(p.mm)) count(mm.val, p.mm, rate); else setText(mm.val, '');
  }

  function bar(box, segs) {
    if (box.children.length !== segs.length) {
      box.textContent = '';
      segs.forEach(function (sg) { var b = el('span', 'act-seg ' + sg.cls); b.title = sg.name; box.append(b); });
    }
    segs.forEach(function (sg, i) {
      var b = box.children[i];
      b.style.setProperty('--v', Math.max(0, sg.v || 0));
      b.classList.toggle('is-none', !(sg.v > 0));
    });
    if (reduce() || !on) { box._at = null; return; }
    // Measured as the frame begins, in the layout it was going to make anyway.
    requestAnimationFrame(function () { slideBar(box); });
  }

  /* Each segment is set at once to its new place, then eased there from its old one by a
     transform alone, so the bar is laid out once an answer rather than on every frame. */
  function slideBar(box) {
    var r = box.getBoundingClientRect();
    if (!r.width) return;
    var kids = toArray(box.children);
    kids.forEach(function (b) { if (b._slide) { b._slide.cancel(); b._slide = null; } });
    var was = box._at;
    box._at = kids.map(function (b) { var q = b.getBoundingClientRect(); return [q.left - r.left, q.width, r.width]; });
    if (!was || was.length !== kids.length || !box.animate) return;
    kids.forEach(function (b, i) {
      // Kept as shares of the bar, so a bar that changed width eases from where it was in it.
      var k = r.width / was[i][2];
      var x = was[i][0] * k;
      var w = was[i][1] * k;
      var now = box._at[i];
      if (now[1] < 0.5 || Math.abs(x - now[0]) + Math.abs(w - now[1]) < 0.5) return;
      b._slide = b.animate([{ transform: 'translateX(' + (x - now[0]).toFixed(2) + 'px) scaleX(' + (w / now[1]).toFixed(4) + ')' }, { transform: 'none' }],
        { duration: BAR_MS, easing: EASE_OUT });
    });
  }

  function keys(list, items) {
    var sig = items.map(function (k) { return k.cls; }).join();
    if (list._sig !== sig) {
      list.textContent = '';
      items.forEach(function (k) {
        var li = el('li', 'act-key ' + k.cls);
        var dot = el('span', 'space-dot');
        dot.setAttribute('aria-hidden', 'true');
        var name = el('span', 'act-key__name', k.name);
        name.append(el('small', 'act-key__note'));
        add(li, dot, name, el('span', 'act-key__val'));
        list.append(li);
      });
      list._sig = sig;
    }
    items.forEach(function (k, i) {
      var li = list.children[i];
      var note = li.querySelector('.act-key__note');
      setText(note, k.note || '');
      note.hidden = !k.note;
      count(li.querySelector('.act-key__val'), k.v, k.fmt);
    });
  }

  /* The server as Docker tells it: "Server · 10 cores · 16 GB", or nothing. */
  function serverNote(d) {
    var parts = [];
    if (known(d.cores)) parts.push(plural(d.cores, 'core'));
    if (memTotal()) parts.push(Math.round(memTotal() / GIB) + ' GB');
    return parts.length ? ['Server'].concat(parts).join('\u00a0·\u00a0') : '';
  }

  function paintRes(d) {
    var p = d.point;
    var s = d.sources;
    var total = memTotal();
    setText(N.resNote, serverNote(d));
    var quiet = [];
    if (s.plex === 'down') quiet.push({ warn: true, text: 'Plex isn’t answering, so the server’s CPU and memory aren’t known. The apps below are.' });
    else if (s.plex === 'off') quiet.push({ text: 'Set up Plex to see the server’s CPU and memory.' });
    if (s.docker === 'down') quiet.push({ warn: true, text: 'The Docker proxy isn’t answering, so apps in containers count as everything else.' });
    else if (s.docker === 'off') quiet.push({ text: 'Add a read-only Docker proxy in Settings to tell the apps apart, and to see memory in GB.' });
    else if (s.docker !== 'wait' && s.plex !== 'off' && !total) quiet.push({ text: 'Docker didn’t say how much memory the server has, so memory is shown as a share.' });
    N.resSay.textContent = '';
    quiet.forEach(function (q) {
      var line = el('span', 'act-quiet__line' + (q.warn ? ' is-warn' : ''));
      if (q.warn) line.append(icon('i-triangle-exclamation'));
      line.append(document.createTextNode(q.text));
      N.resSay.append(line);
    });
    N.resSay.hidden = !quiet.length;
    var listed = APPS.filter(function (a) { return appsOf(p)[a.id]; });
    var transcoding = d.sessions.filter(function (x) { return x.transcode; }).length;
    var unpacking = d.downloads && d.downloads.items.some(function (x) { return x.state === 'unpacking'; });
    function noteOf(id) {
      if (id === 'plex' && transcoding) return 'transcoding ' + plural(transcoding, 'stream');
      if (id === 'nzbget' && unpacking) return 'unpacking';
      return '';
    }
    var elseName = s.docker === 'ok' ? 'Everything else' : 'Other apps';
    [0, 1].forEach(function (i) {
      var card = i === 0 ? N.cpu : N.mem;
      var fmt = i === 0 ? pct : memFmt();
      var all = whole(p, i);
      count(card.fig, all, i === 0 || !total ? pct : gbOnly);
      setText(card.of, i === 1 && all !== null && total ? ' of ' + Math.round(total / GIB) + ' GB' : '');
      // In percent, only Plex has a share of the memory to show.
      var shown = i === 1 && !total ? listed.filter(function (a) { return app(p, a.id, 1) !== null; }) : listed;
      var segs = shown.map(function (a) { return { cls: 'act-c--' + a.id, name: a.name, v: app(p, a.id, i) }; });
      var rest = elseOf(p, i);
      var cap = i === 0 ? 100 : total || 100;
      if (all !== null) {
        segs.push({ cls: 'act-c--other', name: elseName, v: rest });
        segs.push({ cls: 'act-c--free', name: i === 0 ? 'Idle' : 'Free', v: Math.max(0, cap - all) });
      } else {
        segs.push({ cls: 'act-c--free', name: 'Not known', v: Math.max(0, cap - knownSum(p, i)) });
      }
      bar(card.bar, segs);
      var items = shown.map(function (a) { return { cls: 'act-c--' + a.id, name: a.name, v: app(p, a.id, i), fmt: fmt, note: i === 0 ? noteOf(a.id) : '' }; });
      if (all !== null) items.push({ cls: 'act-c--other', name: elseName, v: rest, fmt: fmt });
      if (i === 1 && all !== null) items.push({ cls: 'act-c--free', name: 'Free', v: Math.max(0, cap - all), fmt: fmt });
      keys(card.keys, items);
    });
  }

  /* A link watch/detail.js opens the title from, over the panel. */
  function titleLink(cls, t) {
    var a = el('a', cls);
    watch.address.name(t.ref, t.title);
    a.setAttribute('href', watch.address.path('/#title=' + t.ref));
    a.setAttribute('data-title-ref', t.ref);
    a.setAttribute('data-title', t.title);
    a.append(el('span', '', t.title));
    return a;
  }

  function work(o) {
    var li = el('li', 'act-work' + (o.cls ? ' ' + o.cls : ''));
    var ic = el('span', 'act-work__ic');
    ic.append(icon(o.icon));
    var text = el('span', 'act-work__text');
    var name = el('b', '', o.href ? '' : o.name);
    if (o.href) {
      var to = el('a', 'act-work__open', o.name);
      to.setAttribute('href', o.href);
      name.append(to);
    }
    if (o.opens) name.append(titleLink('act-work__open', o.opens));
    text.append(name);
    if (o.sub) text.append(el('small', '', o.sub));
    var state = el('span', 'act-work__state' + (o.stateCls ? ' ' + o.stateCls : ''), o.state || '');
    if (o.opens || o.href) state.append(icon('i-chevron-right'));
    add(li, ic, text, state);
    if (o.titles) {
      var titles = el('ul', 'act-work__titles');
      o.titles.forEach(function (t) {
        var a = titleLink('act-work__title', t);
        a.append(icon('i-chevron-right'));
        titles.append(add(el('li'), a));
      });
      li.append(titles);
    }
    if (o.all) {
      var all = el('a', 'act-work__all', o.all[0]);
      all.setAttribute('href', o.all[1]);
      all.append(icon('i-chevron-right'));
      li.append(all);
    }
    if (o.bar !== undefined) {
      var line = el('span', 'act-line');
      line.setAttribute('aria-hidden', 'true');
      var fill = el('span', 'act-line__fill');
      fill.style.setProperty('--w', o.bar);
      line.append(fill);
      li.append(line);
    }
    li._key = o.key;
    return li;
  }

  function paintWork(d) {
    var list = [];
    var wk = d.work;
    var q = d.downloads;
    var going = q && q.items.filter(function (x) { return x.state === 'downloading'; })[0];
    if (going) {
      list.push({ key: 'dl', icon: 'i-download', name: going.title, sub: 'Downloading\u00a0·\u00a0NZBGet\u00a0·\u00a0' + rate(q.rate),
        state: Math.round(going.done / Math.max(1, going.size) * 100) + '%', stateCls: 'is-num', bar: going.done / Math.max(1, going.size) });
    }
    if (d.sources.nzbget === 'down') {
      list.push({ key: 'nzbdown', icon: 'i-triangle-exclamation', cls: 'act-work--warn', name: 'Downloads', sub: 'Can’t see them while NZBGet isn’t answering.', needs: true });
    }
    // What the download engine and eviction say: what waits on an admin, or what goes on by itself.
    (wk.care || []).forEach(function (c) {
      var key = 'care:' + c.line + (c.why || '');
      list.push(c.needs_you
        // One with a page that puts it right opens it.
        ? { key: key, icon: 'i-triangle-exclamation', cls: 'act-work--warn' + (c.to ? ' act-work--open' : ''), name: c.line, sub: 'Needs you' + (c.why ? '\u00a0·\u00a0' + c.why : ''), needs: true, href: c.to, all: c.more }
        : { key: key, icon: 'i-rotate-right', name: c.line, sub: c.why, all: c.more });
    });
    var found = Object.keys(wk.searching || {}).reduce(function (s, k) { return s + wk.searching[k]; }, 0);
    if (found) {
      // The first few by name; the count is of all of them.
      var titles = wk.searching_titles || [];
      var only = found === 1 ? titles[0] : null;
      list.push({ key: 'search', icon: 'i-magnifying-glass', cls: only ? 'act-work--open' : '',
        name: only ? 'Searching for ' : 'Searching for ' + plural(found, 'title'),
        opens: only, titles: !only && titles.length ? titles : null,
        // Downloads lists every search.
        all: titles.length && found > titles.length ? ['and ' + (found - titles.length) + ' more', '/downloads'] : null });
    }
    if (wk.scanning) list.push({ key: 'scan', icon: 'i-rotate-right', name: 'Scanning the library', sub: 'Reading what is on the disks', state: 'Scanning', stateCls: 'is-busy' });
    // Not yet asked: nothing is said to be quiet.
    var asking = { key: 'asking', icon: 'i-rotate-right', name: 'Asking what mediaman is doing…' };
    if (wk.care === null) list.push(asking);
    if (!list.length) list.push({ key: 'calm', icon: 'i-circle-check', cls: 'act-work--calm', name: 'Nothing to do right now', sub: 'Downloads and searches show here as they start' });
    if (wk.ai) {
      list.push({ key: 'ai', icon: 'i-sparkles', name: 'AI search', sub: wk.ai.running ? 'Answering a search now' : wk.ai.at ? 'Last asked ' + ago(wk.ai.at, d.at) : 'Not asked yet',
        state: wk.ai.running ? 'Thinking' : 'Idle', stateCls: wk.ai.running ? 'is-busy' : 'is-quiet' });
    }
    if (showing === 'needs') {
      list = list.filter(function (o) { return o.needs; });
      if (!list.length) list.push(wk.care === null ? asking : { key: 'calm-needs', icon: 'i-circle-check', cls: 'act-work--calm', name: 'Nothing needs you', sub: 'What mediaman can’t sort out by itself shows here' });
    }
    // Two seasons of a show can say the same: each row still needs a key of its own.
    var taken = {};
    list.forEach(function (o) { while (taken[o.key]) o.key += '+'; taken[o.key] = true; });
    var sig = JSON.stringify(list);
    if (N.works._sig === sig) return;
    N.works._sig = sig;
    var had = {};
    toArray(N.works.children).forEach(function (li) { had[li._key] = li; });
    var rows = list.map(function (o) {
      var old = had[o.key];
      var said = JSON.stringify(o);
      if (old && old._said === said) return old;
      var li = work(o);
      li._said = said;
      if (!old && N.works._drawn && !reduce()) li.classList.add('is-new');
      return li;
    });
    // An unchanged row stays where it is: taken out and put back, it loses the focus and a press on it.
    toArray(N.works.children).forEach(function (li) { if (rows.indexOf(li) < 0) li.remove(); });
    rows.forEach(function (li, i) { if (N.works.children[i] !== li) N.works.insertBefore(li, N.works.children[i] || null); });
    N.works._drawn = true;
  }

  function paintTiles(d) {
    var p = d.point;
    count(N.tDown.n, p.down, rate);
    setText(N.tDown.sub, 'Up ' + rate(p.up));
    count(N.tCpu.n, p.cpu, pct);
    setText(N.tCpu.sub, known(d.cores) ? 'of ' + plural(d.cores, 'core') : 'of the server');
    count(N.tMem.n, whole(p, 1), memFmt());
    setText(N.tMem.sub, memTotal() ? 'of ' + Math.round(memTotal() / GIB) + ' GB' : 'of the server');
    N.tCpu.node.classList.toggle('is-unknown', !known(p.cpu));
    N.tMem.node.classList.toggle('is-unknown', whole(p, 1) === null);
  }

  /* Whether the history has come as far back as the period goes. */
  function collecting() {
    if (period.id === 'live') return null;
    var since = data && data.since;
    var start = windowEnd() - period.span;
    if (since && since <= start + period.span / 40) return null;
    var today = new Date(since * 1000).toDateString() === new Date().toDateString();
    return since ? 'Collecting since ' + clock(since, !today) : 'Collecting from now on';
  }

  /* What stands in for a graph with nothing to draw yet: on its way, failed or not begun. */
  function waiting() {
    if (period.id === 'live') return data.live.length ? null : 'Nothing recorded yet';
    var h = hist[period.id];
    if (!h) return histFailed[period.id] ? 'Can’t load ' + period.note + '\u00a0·\u00a0trying again' : 'Loading ' + period.note + '…';
    return h.points.some(function (p) { return !p.partial; }) ? null : 'Nothing recorded yet';
  }

  function paintCharts() {
    var c = collecting();
    var wait = waiting();
    setText(N.netNote, period.note);
    var said = {};
    Object.keys(charts).forEach(function (k) {
      var ch = charts[k];
      var m = modelOf(k);
      ch.draw(m);
      ch.note(wait || c, !wait && !!c);
      said[k] = wait ? wait.replace(/…$/, '') + '.' : summary(m) + (c ? ' ' + c + '.' : '');
      if (ch.top) {
        setText(ch.top, k === 'mem' && memTotal() ? gbTick(m.max) : pct(m.max));
        ch.top.hidden = !!wait;
      }
      if (k === 'net') {
        setText(N.netMax, scaleRate(m.max));
        setText(N.upMax, scaleRate(m.upMax));
        // With nothing drawn a scale measures nothing.
        N.netMax.hidden = !!wait;
        N.upMax.hidden = !!wait || !m.upKnown;
      }
    });
    setText(N.kDown, rate(data.point.down));
    setText(N.kUp, rate(data.point.up));
    N.netGrow.setAttribute('aria-label', 'Network, ' + period.note + '. ' + said.net + ' Show larger');
    [N.cpu, N.mem].forEach(function (card, i) {
      card.grow.setAttribute('aria-label', card.grow._label + ', ' + period.note + '. ' + said[i ? 'mem' : 'cpu'] + ' Show larger');
    });
    if (big) big.paint();
  }

  function paint() {
    if (!data) return;
    if (!built) build();
    var line = sayLine(data);
    N.say.classList.toggle('act-say--warn', !!line.warn);
    setText(N.say, line.text);
    paintTiles(data);
    paintRows(data);
    paintRes(data);
    paintWork(data);
    paintPeriods(false);
    paintShows(false);
    paintCharts();
  }

  function paintFoot() {
    if (!foot) return;
    var sayNode = foot.querySelector('.act-foot__say');
    foot.classList.toggle('is-stale', failed);
    setText(sayNode, signedOff ? 'Signed out\u00a0·\u00a0sign in again' : failed ? 'Can’t reach mediaman\u00a0·\u00a0retrying' : 'Updated live\u00a0·\u00a0every 2 s');
  }

  /* A paint that throws leaves the graphs saying so, once in the console, and the asking going on. */
  var broken = false;
  function allCharts() {
    return Object.keys(charts).map(function (k) { return charts[k]; }).concat(big ? [big.chart] : []);
  }
  function safely(fn) {
    try {
      fn();
      if (broken) allCharts().forEach(function (ch) { ch.box.classList.remove('is-broken'); });
      broken = false;
    } catch (e) {
      if (!broken && window.console) console.error(e);
      broken = true;
      allCharts().forEach(function (ch) {
        ch.box.classList.add('is-broken');
        ch.note('Can’t show this graph\u00a0·\u00a0trying again');
        // What a screen reader hears is put right by the next paint that works.
        var named = ch.box.closest('.act-grow') || ch.box;
        named.setAttribute('aria-label', named._label + ', ' + period.note + '. Can’t show this graph. Trying again.' + (named === ch.box ? '' : ' Show larger'));
      });
    }
  }

  /* A 401 that MM.api did not send on to sign-in: asking again would only be refused. */
  function signedOut(err) {
    if (!err || err.status !== 401) return false;
    signedOff = true;
    failed = true;
    paintFoot();
    if (!data) {
      // With nothing drawn yet, the skeleton would wait for an answer that never comes.
      pane.textContent = '';
      var s = el('div', 'space-say');
      s.setAttribute('role', 'status');
      pane.append(add(s, el('b', '', 'Signed out'), el('span', '', 'Sign in again to see it live.')));
      built = false;
    }
    return true;
  }

  function failure() {
    // Already told: rebuilding it every few seconds would read the alert out again and drop focus.
    var told = pane.querySelector('.space-say[role="alert"]');
    if (told) {
      var asking = told.querySelector('button[aria-busy="true"]');
      // Busy long enough to be seen, even when the answer is quick.
      if (asking) setTimeout(function () { ready(asking); }, Math.max(0, RETRY_SEEN_MS - (performance.now() - asking.askedAt)));
      return;
    }
    pane.textContent = '';
    var s = el('div', 'space-say');
    s.setAttribute('role', 'alert');
    var again = el('button', 'btn btn--secondary act-retry', 'Try again');
    again.type = 'button';
    again.prepend(icon('i-rotate-right'));
    again.addEventListener('click', function () {
      if (again.getAttribute('aria-busy') === 'true') return;
      again.setAttribute('aria-busy', 'true');
      again.setAttribute('aria-disabled', 'true');
      again.askedAt = performance.now();
      tick();
    });
    add(s, el('b', '', 'Couldn’t load activity'), el('span', '', 'Check the connection and try again.'), again);
    pane.append(s);
    built = false;
  }

  function ready(button) {
    button.removeAttribute('aria-busy');
    button.removeAttribute('aria-disabled');
  }

  /* ── Asking ── */

  function tick() {
    clearTimeout(timer);
    if (!on || signedOff) return;
    var mine = gen;
    MM.api.get('/api/activity').then(function (d) {
      if (mine !== gen || !on) return;
      var now = performance.now();
      if (lastAnswer) slideMs = Math.max(EVERY, Math.min(2 * EVERY, now - lastAnswer));
      lastAnswer = now;
      // What the server has let go of is kept until it has slid off the left edge.
      if (data && d.live && d.live.length) {
        var first = d.live[0].at;
        var edge = d.at - PERIODS[0].span - 2 * EVERY / 1000;
        d.live = data.live.filter(function (p) { return p.at < first && p.at >= edge; }).concat(d.live);
      }
      data = d;
      partial = false;
      failed = false;
      safely(paint);
      paintFoot();
    }, function (err) {
      if (mine !== gen || !on) return;
      if (signedOut(err)) return;
      failed = true;
      paintFoot();
      // With no source heard from, nothing on show would ever stop saying it is being asked.
      if (!data || partial) failure();
    }).then(again, again);
    function again() { if (mine === gen && on) timer = setTimeout(MM.api.poll(tick), EVERY); }
  }

  function loadHistory(p) {
    clearTimeout(histTimer);
    if (!on || signedOff || p.id === 'live') return;
    var mine = gen;
    MM.api.get('/api/activity/history?period=' + p.id).then(function (h) {
      if (mine !== gen) return;
      hist[p.id] = h;
      histFailed[p.id] = false;
      if (period === p && data && built) safely(paintCharts);
    }, function (err) {
      if (mine !== gen || signedOut(err)) return;
      histFailed[p.id] = true;
      if (period === p && data && built) safely(paintCharts);
    }).then(again, again);
    function again() { if (mine === gen && on && period === p) histTimer = setTimeout(function () { loadHistory(p); }, p.every); }
  }

  function choose(id) {
    var p = PERIODS.filter(function (x) { return x.id === id; })[0];
    if (!p || p === period) return;
    period = p;
    paintPeriods(true);
    if (data && built) safely(paintCharts);
    loadHistory(p);
  }

  function start() {
    if (on) return;
    on = true;
    signedOff = false;
    gen++;
    if (!data) {
      if (!pane.querySelector('.space-skel')) skeleton();
      showKnown();
    } else {
      // Back on show: the graphs are measured again, then counted on from where they were.
      requestAnimationFrame(function () { Object.keys(charts).forEach(function (k) { charts[k].w = 0; }); safely(paint); });
    }
    tick();
    loadHistory(period);
  }

  /* What the server knows without asking a source, on show until the first whole answer. */
  function showKnown() {
    var mine = gen;
    MM.api.get('/api/activity?known=true').then(function (d) {
      // Not over the failure notice, which a whole answer alone takes away.
      if (mine !== gen || !on || data || failed) return;
      data = d;
      partial = true;
      safely(paint);
      paintFoot();
    }, function () {});
  }

  function stop() {
    if (!on) return;
    on = false;
    gen++;
    lastAnswer = 0;
    clearTimeout(timer);
    clearTimeout(histTimer);
    if (big) shrink(false);
  }

  function skeleton() {
    pane.textContent = '';
    var box = el('div', 'space-skel');
    box.setAttribute('aria-busy', 'true');
    var sk = function (cls) { return el('span', 'skel ' + cls); };
    add(box, sk('space-skel__line'), sk('act-skel__tiles'), sk('act-skel__graph'));
    for (var i = 0; i < 3; i++) box.append(sk('space-skel__row'));
    box.append(el('span', 'sr-only', 'Loading'));
    pane.append(box);
  }

  document.addEventListener('visibilitychange', function () {
    if (!on) return;
    // A new generation, so an answer still on its way does not ask again while hidden.
    gen++;
    clearTimeout(timer);
    clearTimeout(histTimer);
    if (!document.hidden) { tick(); loadHistory(period); }
  });

  /* ── One graph, grown into the panel ── */

  var GROWN = {
    net: { title: 'Network', legend: [['act-c--dl', 'Down'], ['act-c--up', 'Up']] },
    cpu: { title: 'CPU by app' },
    mem: { title: 'Memory by app' }
  };

  /* A crosshair's values, said once the finger or the keys rest. */
  var sayTimer = null;
  function say(lines) {
    if (!big) return;
    clearTimeout(sayTimer);
    sayTimer = setTimeout(function () {
      if (!big) return;
      big.live.textContent = lines.when + ': ' + lines.rows.map(function (r) { return r.name + ' ' + r.value; }).join(', ');
    }, 250);
  }

  /* Memory up the side of a grown graph, all in GB so its foot reads 0 GB. */
  function gbTick(b) { var g = b / GIB; return (g >= 10 || g === Math.round(g) ? Math.round(g) : g.toFixed(1)) + '\u00a0GB'; }

  function axisTicks(max, fmt, n) {
    var out = [];
    for (var i = n; i >= 0; i--) out.push(fmt(max * i / n));
    return out;
  }

  function grow(name) {
    if (big || !charts[name]) return;
    var from = charts[name];
    var spec = GROWN[name];
    var layer = el('div', 'act-big');
    layer.setAttribute('role', 'group');
    layer.setAttribute('aria-label', spec.title + ', larger');
    var head = el('div', 'act-big__head');
    var title = el('h3', 'act-big__title', spec.title);
    var note = el('span', 'act-big__note');
    var close = el('button', 'act-big__close');
    close.type = 'button';
    close.setAttribute('aria-label', 'Show smaller');
    close.append(icon('i-compress'));
    close.addEventListener('click', function () { shrink(true); });
    add(head, add(el('div', 'act-big__titles'), title, note), close);
    var periods = periodControl();
    var chart = new Chart(name + '-big', from.kind, { tip: from.opts.tip, said: say, big: true });
    chart.box.tabIndex = 0;
    chart.box.setAttribute('role', 'img');
    chart.box._label = spec.title;
    var plot = el('div', 'act-big__plot');
    var yAxis = el('div', 'act-big__y');
    yAxis.setAttribute('aria-hidden', 'true');
    add(plot, chart.box, yAxis);
    var legend = el('ul', 'act-big__legend');
    var live = el('p', 'sr-only');
    live.setAttribute('aria-live', 'polite');
    var help = el('p', 'act-big__help', 'Drag along the graph, or use the arrow keys, to read it.');
    add(layer, head, periods, plot, chart.axis, legend, help, live);
    chart.box.addEventListener('keydown', function (e) { readByKeys(chart, e); });
    chart.box.addEventListener('blur', function () { chart.point(null); });

    var lift = toArray(panel.querySelectorAll(':scope > .space__head, :scope > .space__panes, :scope > .space__foot'));
    lift.forEach(function (n) { n.inert = true; });
    panel.append(layer);
    panel.classList.add('has-big');
    big = {
      name: name,
      layer: layer,
      chart: chart,
      from: from,
      live: live,
      lift: lift,
      paint: function () {
        var m = modelOf(name);
        chart.draw(m);
        var c = collecting();
        var wait = waiting();
        setText(note, period.note + (c ? '\u00a0·\u00a0' + lower(c) : ''));
        chart.note(wait || c, !wait && !!c);
        chart.box.setAttribute('aria-label', spec.title + ', ' + period.note + '. ' + (wait ? wait.replace(/…$/, '') + '.' : summary(m)) + ' Use the arrow keys to read it.');
        var fmt = name === 'net' ? rate : name === 'cpu' ? pct : memFmt();
        var ticks = name === 'net' ? [scaleRate(m.max), scaleRate(m.max / 2), '0', m.upKnown ? scaleRate(m.upMax) : '']
          : axisTicks(m.max, name === 'mem' && memTotal() ? gbTick : fmt, 4);
        var ys = chart.lines || [];
        if (wait) ticks = [];
        yAxis.replaceChildren.apply(yAxis, ticks.map(function (t, i) { var s = el('span', 'act-big__tick', t); s.style.top = (ys[i] || 0) + 'px'; return s; }));
        var items = name === 'net'
          ? [['act-c--dl', 'Down', rate(data.point.down)], ['act-c--up', 'Up', rate(data.point.up)]]
          : APPS.filter(function (a) { return appsOf(data.point)[a.id] && (name === 'cpu' || memTotal() || app(data.point, a.id, 1) !== null); }).map(function (a) { return ['act-c--' + a.id, a.name, fmt(app(data.point, a.id, name === 'cpu' ? 0 : 1))]; })
            .concat(whole(data.point, name === 'cpu' ? 0 : 1) !== null ? [['act-c--other', data.sources.docker === 'ok' ? 'Everything else' : 'Other apps', fmt(elseOf(data.point, name === 'cpu' ? 0 : 1))]] : []);
        legend.replaceChildren.apply(legend, items.map(function (it) {
          var li = el('li', 'act-key ' + it[0]);
          var dot = el('span', 'space-dot');
          dot.setAttribute('aria-hidden', 'true');
          add(li, dot, el('span', 'act-key__name', it[1]), el('span', 'act-key__val', it[2]));
          return li;
        }));
      }
    };
    paintPeriods(false);
    requestAnimationFrame(function () {
      big.paint();
      paintPeriods(false);
      chart.box.focus({ preventScroll: true });
      if (reduce() || !layer.animate) return;
      var a = from.box.getBoundingClientRect();
      var b = chart.box.getBoundingClientRect();
      var sx = a.width / Math.max(1, b.width);
      var sy = a.height / Math.max(1, b.height);
      var dx = a.left - b.left;
      var dy = a.top - b.top;
      chart.box.animate([
        { transform: 'translate(' + dx + 'px,' + dy + 'px) scale(' + sx + ',' + sy + ')' },
        { transform: 'none' }
      ], { duration: 420, easing: 'cubic-bezier(.32,.72,0,1)' });
      layer.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, easing: 'ease-out' });
      toArray(layer.children).forEach(function (n, i) {
        if (n === plot) return;
        n.animate([{ opacity: 0, transform: 'translateY(' + (8 + i * 2) + 'px)' }, { opacity: 1, transform: 'none' }], { duration: 360, delay: 60 + i * 25, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'backwards' });
      });
    });
  }

  function shrink(focusBack) {
    if (!big) return;
    var was = big;
    big = null;
    was.lift.forEach(function (n) { n.inert = false; });
    // The tab's panes but the one on show stay out of reach, as space.js keeps them.
    toArray(root.querySelectorAll('.space-pane:not(.is-on)')).forEach(function (n) { n.inert = true; });
    panel.classList.remove('has-big');
    var target = was.from.box.parentNode;
    function gone() { was.layer.remove(); }
    if (reduce() || !was.layer.animate) gone();
    else {
      var a = target.getBoundingClientRect();
      var b = was.chart.box.getBoundingClientRect();
      was.chart.box.animate([
        { transform: 'none' },
        { transform: 'translate(' + (a.left - b.left) + 'px,' + (a.top - b.top) + 'px) scale(' + a.width / Math.max(1, b.width) + ',' + a.height / Math.max(1, b.height) + ')' }
      ], { duration: 320, easing: 'cubic-bezier(.4,0,.2,1)', fill: 'forwards' });
      was.layer.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 320, easing: 'ease-in', fill: 'forwards' }).onfinish = gone;
    }
    if (focusBack) target.focus({ preventScroll: true });
  }

  // Escape puts a grown graph back before it closes the panel (space.js leaves a handled one).
  root.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && big && !e.defaultPrevented) { e.preventDefault(); shrink(true); }
  });

  window.addEventListener('resize', function () {
    if (!on || !data) return;
    Object.keys(charts).forEach(function (k) { charts[k].w = 0; });
    paintPeriods(false);
    paintShows(false);
    safely(paintCharts);
  });

  // Opened at Activity by its address before this file ran.
  var tabNow = byId('space-tab-activity');
  if (root.classList.contains('is-open') && tabNow && tabNow.getAttribute('aria-selected') === 'true') start();

  watch.activity = { shown: function (yes) { if (yes) start(); else stop(); }, periods: PERIODS, choose: choose, grow: grow, shrink: shrink, isGrown: function () { return !!big; } };
})();
