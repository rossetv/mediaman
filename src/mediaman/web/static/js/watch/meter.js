/* Watch: the storage meter in the top bar, for admins. It says what is available (the free space
 * above what each disk keeps free, plus what is reclaimable), with a little bar of what stays,
 * what is reclaimable and what is free. A press opens Disk space (nav.js). Needs core/api.js and
 * core/dom.js; takes the disks' newer figures from panel/disks.js as they come.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;

  var AGAIN_MS = [2000, 5000, 15000, 60000]; // while the meter has no figures, or newer ones are read
  var DONE_MS = 150; // keeps and deletes that end within this of each other ask for the figures once
  var GIB = 1024 * 1024 * 1024;

  var stats = null;
  var failed = false;
  var asked = 0;
  var asks = 0; // asks in a row that did not bring the newest figures
  var timer = null;
  var open = false; // Disk space is on show

  function add(node) {
    for (var i = 1; i < arguments.length; i++) if (arguments[i]) node.append(arguments[i]);
    return node;
  }

  /* "1.17 TB", "58.4 TB", "201 TB", "445 GB", "20.5 GB": three figures at most. */
  function fig(v) { return v >= 100 ? String(Math.round(v)) : v.toFixed(v >= 10 ? 1 : 2).replace(/\.?0+$/, ''); }
  function unitOf(n) {
    var gb = (n || 0) / GIB;
    var tb = gb / 1024;
    if (tb >= 1000) return { name: 'PB', div: GIB * 1048576 };
    if (gb >= 1000) return { name: 'TB', div: GIB * 1024 };
    return { name: 'GB', div: GIB };
  }
  function size(n) {
    var gb = (n || 0) / GIB;
    var tb = gb / 1024;
    if (tb >= 1000) return fig(tb / 1024) + '\u00a0PB';
    if (gb >= 1000) return fig(tb) + '\u00a0TB';
    if (gb >= 100) return Math.round(gb) + '\u00a0GB';
    var r = Math.round(gb * 10) / 10;
    return n > 0 && !r ? '<0.1\u00a0GB' : r + '\u00a0GB';
  }

  /* A size that counts from what it said to *bytes*. */
  function countTo(node, bytes) {
    var from = node.__bytes;
    node.__bytes = bytes;
    if (node.__run) cancelAnimationFrame(node.__run);
    var calm = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (from === undefined || from === bytes || calm) { node.textContent = size(bytes); return; }
    var t0 = performance.now();
    var ms = 700;
    var u = unitOf(bytes);
    var two = u.name !== 'GB' && /\.\d\d\s/.test(size(bytes));
    // Where size() moves up to this unit.
    var floor = (u.name === 'PB' ? 1000 * 1024 : 1000) * GIB;
    (function step(now) {
      var k = Math.min(1, (now - t0) / ms);
      var v = from + (bytes - from) * (1 - Math.pow(1 - k, 3));
      // A figure that ends with two decimals keeps two while it runs, so it does not twitch.
      node.textContent = k >= 1 ? size(bytes) : two && v >= floor ? (v / u.div).toFixed(2) + '\u00a0' + u.name : (v > 0 && !Math.round(v / GIB * 10) ? '0\u00a0GB' : size(v));
      node.__run = k < 1 ? requestAnimationFrame(step) : null;
    })(t0);
  }

  /* What is reclaimable and counts towards Available: none with eviction off. */
  function counted() { return stats.storage.would_be ? 0 : stats.storage.reclaimable_bytes; }

  // Nothing to read because no library folder is set, which is not a failed disk.
  function noPaths() { return !stats.storage.readable && !stats.storage.disks.length; }

  function meters() { return Array.prototype.slice.call(D.querySelectorAll('.space-meter')); }

  function label() {
    var s = stats.storage;
    return 'Storage: ' + size(s.available_bytes) + ' available of ' + size(s.total_bytes) + ': ' +
      size(s.free_bytes) + ' free and ' + size(counted()) + ' reclaimable' + (stats.outdated ? ', being read again' : '');
  }

  function render() {
    // Figures from before the person's own press are drawn dim, until those that show it come.
    D.documentElement.classList.toggle('has-old-figures', !failed && !!stats && !!stats.outdated);
    meters().forEach(function (b) {
      if (!stats && !failed) return; // still loading
      b.removeAttribute('aria-busy');
      var s = !failed && stats && stats.storage;
      if (!s || !s.readable || !s.total_bytes) {
        b.textContent = '';
        b.className = 'space-meter';
        var unset = !!s && stats.show_storage && noPaths();
        // Figures that did not come are asked for again; meanwhile the meter says so.
        var cant = !s ? 'Can’t load' : stats.show_storage && !unset ? 'Can’t read' : '';
        var words = cant || (unset ? 'Not set up' : 'Storage');
        if (cant || unset) b.classList.add('space-meter--off');
        var said = el('span', 'space-meter__say', words);
        if (cant) said.append(el('span', 'space-meter__word', ' storage'));
        // The words lie over the blank room the figures would fill, so nothing in the header moves.
        add(b, el('span', 'space-meter__bar space-meter__blank'), el('span', 'space-meter__free space-meter__room space-meter__blank'),
          add(el('span', 'space-meter__off'), MM.dom.icon('i-hard-drive'), said));
        b.setAttribute('aria-label', (!s ? 'Storage: couldn’t load' : cant ? 'Storage: the disks can’t be read' : unset ? 'Storage, not set up' : words));
        return;
      }
      b.className = 'space-meter' + (s.level ? ' space-meter--' + s.level : '');
      var bar = b.querySelector('.space-meter__bar');
      var count = b.querySelector('.space-meter__free > .space-count');
      if (!bar || !count) {
        b.textContent = '';
        bar = add(el('span', 'space-meter__bar'), el('span', 'space-meter__held'), el('span', 'space-meter__fill'));
        var free = el('span', 'space-meter__free space-meter__room');
        count = el('span', 'space-count');
        add(free, count, el('span', 'space-meter__word', ' available'));
        add(b, bar, free);
      }
      bar.firstChild.style.setProperty('--held', 1 - s.free_bytes / s.total_bytes);
      bar.lastChild.style.setProperty('--used', Math.max(0, 1 - (s.free_bytes + counted()) / s.total_bytes));
      countTo(count, s.available_bytes);
      b.setAttribute('aria-label', label());
    });
  }

  function expanded() {
    meters().forEach(function (b) { b.setAttribute('aria-expanded', String(open)); });
  }

  function behind() { return !stats || failed || stats.reading; }

  function seen() { return D.visibilityState !== 'hidden'; }

  /* Asks only until the meter has the newest figures. */
  function schedule() {
    clearTimeout(timer);
    if (!behind()) { asks = 0; return; }
    timer = setTimeout(MM.api.poll(function () { if (seen()) ask(); }), AGAIN_MS[Math.min(asks++, AGAIN_MS.length - 1)]);
  }

  function ask() {
    var mine = ++asked;
    clearTimeout(timer);
    MM.api.get('/api/dashboard/stats').then(function (data) {
      if (mine !== asked) return;
      stats = data;
      failed = false;
      render();
      schedule();
    }, function (err) {
      if (mine !== asked) return;
      // A first reading of the disks takes long on some servers: not a failure.
      var reading = !!(err.data && err.data.detail && err.data.detail.reading);
      // Told that there are none, the figures from before are shown no longer.
      failed = !(reading && !stats) && (!stats || err.status === 503 || failed);
      render();
      schedule();
    });
  }

  D.addEventListener('visibilitychange', function () { if (seen() && behind()) ask(); });

  // What Disk space has read since, it need not ask for.
  D.addEventListener('mm:disks-read', function (e) {
    if (e.detail.failed || !e.detail.data) return;
    asked += 1;
    stats = e.detail.data;
    failed = false;
    render();
    schedule();
  });

  /* A keep or a delete in a title's details changes the figures: those that end together, as a
     show's seasons do, ask for them once. */
  var doneTimer = 0;
  D.addEventListener('mm:watch-admin', function (e) {
    if (!e.detail || e.detail.phase !== 'done') return;
    clearTimeout(doneTimer);
    doneTimer = setTimeout(MM.api.poll(ask), DONE_MS);
  });

  D.addEventListener('mm:you-shown', function (e) {
    open = e.detail.group === 'disk';
    expanded();
  });
  D.addEventListener('mm:you-hidden', function (e) {
    if (e.detail.group !== 'disk') return;
    open = false;
    expanded();
  });

  if (D.readyState === 'complete') ask();
  else window.addEventListener('load', function () { if (!asked) ask(); });
})();
