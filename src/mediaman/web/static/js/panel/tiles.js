/* The panel's first page. The server draws the tiles; this keeps the disk and the downloads on them
 * moving with the feeds the top bar reads, reads the rest anew each time the tiles are shown, draws
 * the line that says what is left to set up, and says on a tile what is wrong with its page.
 *
 * Needs core/api.js, core/dom.js, core/reach.js, downloading.js, downloads/say.js, panel/parts.js
 * and watch/you.js, and for an admin panel/disks.js.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;

  var pane = D.querySelector('[data-you-group="tiles"]');
  var board = pane && pane.querySelector('.stx__body.bd');
  if (!board) return;

  var admin = !board.classList.contains('bd--viewer');
  var engineOn = board.getAttribute('data-engine') === 'on';
  var served = {}; // each part as the server last drew it
  var server = { line: '', bad: false }; // the Connections tile as the server last said it
  var answered = Date.now();
  var setupLine = null;
  var turn = 0;

  var KINDS = [['movie', 'Films', 'movies'], ['tv', 'TV', 'tv'], ['anime', 'Anime', 'anime'], ['other', 'Other', 'other']];
  var OUTAGES = {
    client: 'NZBGet isn’t answering',
    paused: 'NZBGet is paused',
    news_server: 'NZBGet gets no news',
    filing: 'Nothing is added right now'
  };

  function tile(name) { return board.querySelector('[data-tile="' + name + '"]'); }

  function slug(text) { return String(text).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, ''); }

  function two(n) { return n < 10 ? '0' + n : String(n); }

  /* Said beside a tile's name, or, on a small tile, in its line. */
  function mark(name, words) {
    var node = tile(name);
    var at = node && node.querySelector('[data-mark]');
    if (!at || at.getAttribute('data-says') === words) return;
    at.setAttribute('data-says', words);
    at.hidden = !words;
    at.textContent = '';
    if (words) at.append(MM.dom.icon('i-triangle-exclamation'), words);
  }

  function first(title, words) {
    return el('span', 'st-first', [el('b', null, title), el('small', null, words)]);
  }

  /* ── The disks ── */

  var disk = null; // the parts of the Disk space tile, once drawn

  function diskParts() {
    var node = tile('disk');
    var track = el('div', 'space-bar__track');
    var segs = {};
    var keys = {};
    KINDS.concat([['free', 'free', 'free']]).forEach(function (k) {
      var seg = el('span', 'space-seg space-seg--' + k[0] + ' space-c--' + k[2], null, { 'data-k': k[0] });
      if (k[0] !== 'free' && k[0] !== 'other') seg.append(el('i', 'space-seg__room space-hatch', null, { 'aria-hidden': 'true' }));
      segs[k[0]] = seg;
      track.append(seg);
    });
    var key = node.querySelector('[data-v="disk-key"]');
    KINDS.forEach(function (k) {
      keys[k[0]] = el('span', 'dk-key__i space-c--' + k[2], [el('i', 'space-dot'), k[1]]);
      key.append(keys[k[0]]);
    });
    var bar = el('div', 'space-bar', track, { role: 'img' });
    node.querySelector('[data-v="disk-bar"]').append(bar);
    return { fig: node.querySelector('[data-v="disk-fig"]'), bar: bar, segs: segs, keys: keys, key: key };
  }

  function figure(words, rest) {
    disk.fig.textContent = '';
    disk.fig.append(el('b', null, words), rest ? ' ' + rest : '');
  }

  function drawDisks(data) {
    if (!admin) return;
    if (!disk) disk = diskParts();
    var disks = MM.panel.disks;
    var s = data && data.storage;
    var readable = !!(s && s.readable && s.total_bytes);
    disk.bar.hidden = disk.key.hidden = !readable;
    if (!readable) {
      disk.fig.textContent = !s ? 'Can’t load the disks' : !s.configured && !s.disks.length
        ? 'Not set up' : 'The disks can’t be read';
      mark('disk', '');
      return;
    }
    var lost = (s.disks || []).filter(function (d) { return d.readable === false; });
    var on = [];
    if (lost.length && !disks.many()) {
      KINDS.forEach(function (k) {
        var there = s.disks.some(function (d) { return d.readable !== false && disks.kinds(d).indexOf(k[0]) !== -1; });
        if (there) on.push(k[1]);
      });
    }
    var left = disks.without();
    // Named disks make the line too long for one on a phone.
    disk.fig.classList.toggle('is-long', !!(left.length || on.length));
    figure(disks.size(s.available_bytes), 'available of ' + disks.size(s.total_bytes) +
      (left.length ? ', without ' + disks.joined(left) : on.length ? ' on ' + on.join(' & ') : ''));

    var said = [];
    var shown = [];
    KINDS.concat([['free', 'free', 'free']]).forEach(function (k) {
      var kind = s.kinds[k[0]] || {};
      var bytes = k[0] === 'free' ? s.free_bytes : kind.size_bytes || 0;
      var seg = disk.segs[k[0]];
      seg.hidden = !bytes;
      if (disk.keys[k[0]]) disk.keys[k[0]].hidden = !bytes;
      if (!bytes) return;
      shown.push(seg);
      // With eviction off nothing is evicted, so no part of a kind is drawn as open to it.
      var part = s.would_be || k[0] === 'free' || k[0] === 'other' ? 0 : (kind.reclaimable_bytes || 0) / bytes;
      seg.style.setProperty('--v', String(bytes / 1073741824));
      seg.style.setProperty('--part', String(part));
      said.push(disks.size(bytes) + ' ' + k[1]);
    });
    Object.keys(disk.segs).forEach(function (k) {
      disk.segs[k].classList.toggle('space-seg--first', disk.segs[k] === shown[0]);
      disk.segs[k].classList.toggle('space-seg--last', disk.segs[k] === shown[shown.length - 1]);
    });
    disk.bar.setAttribute('aria-label', said.join(', '));
    mark('disk', diskSays(s));
  }

  /* The weightiest: a question, then errors, then a disk that can be unplugged. */
  function diskSays(s) {
    var disks = MM.panel.disks;
    var pool = disks.pool();
    var of = function (test) { return ((pool && pool.disks) || []).filter(test)[0]; };
    var asked = of(disks.asked);
    if (asked) return 'Is ' + asked.name + ' coming back?';
    var bad = of(function (d) { return d.state === 'errors'; });
    if (bad) return bad.name + ' is giving errors';
    var empty = of(function (d) { return d.state === 'empty' || !!d.emptying && d.emptying.rest_moved; });
    if (empty) return 'You can unplug ' + empty.name;
    var trouble = disks.troubles().filter(function (t) {
      if (t.case !== 'unread') return false;
      // Where there are several, one that is away is a question, or nothing yet.
      var read = s.disks.filter(function (d) { return d.key === t.disk; })[0];
      var here = disks.many() && read && disks.listed(read.id);
      return !(here && (here.state === 'away' || here.state === 'gone'));
    })[0];
    return trouble ? trouble.title : '';
  }

  /* ── The downloads ── */

  var drawn = ''; // the titles on the tile, so that only a change of them draws it anew

  function words(row, over, lead) {
    var says = MM.downloads.tell(row, over);
    // As the Downloads page holds it: an admin's row whose copy failed, unless all is stopped.
    var failed = admin && !!row.failure && row.state === 'getting' && !MM.downloads.stopped(row, over);
    var held = says.big === 'On hold';
    var percent = Math.round(row.percent);
    if (lead) {
      if (failed) return 'Didn’t download';
      if (held) return percent > 0 ? 'On hold at ' + percent + '%' : 'On hold';
      return says.time ? says.big + ' left' : says.big;
    }
    var part = MM.downloads.part(row);
    var word = failed ? 'Didn’t download' : held ? 'On hold' : says.time ? says.short : says.big;
    return part ? part + ', ' + word.charAt(0).toLowerCase() + word.slice(1) : word;
  }

  function block(row, lead) {
    var parts = [el('b', null, row.title), el('small', null, '')];
    if (lead) parts.push(el('span', 'gl-bar', el('i')));
    return el('span', null, parts);
  }

  function paintBlock(node, row, over, lead) {
    MM.dom.setText(node.querySelector('small'), words(row, over, lead));
    var bar = node.querySelector('.gl-bar');
    if (!bar) return;
    var says = MM.downloads.tell(row, over);
    bar.hidden = !says.bar || (admin && !!row.failure && row.state === 'getting');
    bar.classList.toggle('is-still', !!says.still);
    bar.firstChild.style.width = Math.max(0, Math.min(100, row.percent || 0)) + '%';
  }

  function poster(row) {
    var art = el('span', 'gl-poster', null, { 'data-v': 'poster-' + slug(row.title) });
    var url = String(row.poster_url || '');
    if (/^\/(?![\/\\])/.test(url)) {
      art.append(el('img', null, null, { alt: '', src: url, 'data-broken-on-error': '' }));
    }
    return art;
  }

  function outageWords(state, over) {
    var code = (state.chip && state.chip.outage) || '';
    if (over.unknown || code === 'off' || code === 'starting') return '';
    if (code) return (admin && OUTAGES[code]) || 'Nothing is moving right now';
    var failed = (state.rows || []).filter(function (r) { return r.failure; }).length;
    if (!failed) return '';
    return (failed === 1 ? 'One' : failed) + ' didn’t download';
  }

  function drawDownloads(state) {
    if (!engineOn || !state) return;
    if (!state.lost) answered = state.at;
    var box = tile('downloads').querySelector('.bd-rows');
    var rows = state.rows || [];
    var later = function (r) { return r.state === 'looking' || r.state === 'later'; };
    var over = MM.downloads.over(state.chip);
    mark('downloads', outageWords(state, over));
    connections(state);
    // Nothing is known yet: the tile stays blank and does not claim there is nothing.
    if (state.unread && !rows.length) return;
    rows = rows.filter(function (r) { return !later(r); }).concat(rows.filter(later));
    var lead = rows[0];
    var next = rows[1];
    var key = rows.length ? [lead.key, lead.poster_url, next && next.key].join(' ') : 'none';
    if (key !== drawn) {
      drawn = key;
      box.textContent = '';
      box.classList.toggle('is-none', !lead);
      if (!lead) {
        box.append(first('Nothing to wait for', 'What you ask for shows here until it is ready'));
      } else {
        box.append(poster(lead), el('span', 'bd-dl', [block(lead, true), next && block(next, false)]));
      }
    }
    if (!lead) return;
    var blocks = box.querySelector('.bd-dl').children;
    paintBlock(blocks[0], lead, over, true);
    if (next) paintBlock(blocks[1], next, over, false);
  }

  /* ── The line of Connections ── */

  function keepServer() {
    var node = tile('connections');
    if (!node) return;
    server = { line: node.querySelector('.bd-line').textContent, bad: node.classList.contains('st-bad') };
  }

  function connections(state) {
    var node = tile('connections');
    if (!node) return;
    var said = server;
    if (MM.reach.lost()) {
      var at = new Date(answered);
      said = { line: 'Answered at ' + two(at.getHours()) + ':' + two(at.getMinutes()), bad: false };
    } else if (state && state.chip && state.chip.outage === 'client') {
      said = { line: OUTAGES.client, bad: true };
    }
    MM.dom.setText(node.querySelector('.bd-line'), said.line);
    node.classList.toggle('st-bad', said.bad);
    mark('libraries', node.hasAttribute('data-plex-silent') ? 'Plex isn’t answering' : '');
  }

  /* ── What is left to set up ── */

  function setup() {
    var left = Number(board.getAttribute('data-setup') || 0);
    if (setupLine && setupLine.getAttribute('data-left') === String(left)) return;
    if (setupLine) {
      setupLine.remove();
      setupLine = null;
    }
    if (!left) return;
    setupLine = MM.parts.note({
      tone: 'line',
      title: left === 1 ? '1 thing left to set up' : left + ' things left to set up',
      action: { label: 'Set up', href: '/?you=settings/setup' }
    });
    setupLine.setAttribute('data-left', String(left));
    board.querySelector('.stx-sec').prepend(setupLine);
  }

  /* ── Read anew ── */

  function keepParts(from) {
    MM.dom.qa('[data-part]', from).forEach(function (node) {
      served[node.getAttribute('data-part')] = node.outerHTML;
    });
  }

  function apply(next) {
    MM.dom.qa('[data-part]', next).forEach(function (node) {
      var name = node.getAttribute('data-part');
      if (served[name] === node.outerHTML) return;
      served[name] = node.outerHTML;
      var at = board.querySelector('[data-part="' + name + '"]');
      if (!at) return;
      at.className = node.className;
      at.toggleAttribute('data-plex-silent', node.hasAttribute('data-plex-silent'));
      at.innerHTML = node.innerHTML;
      if (name === 'connections') keepServer();
    });
    var left = next.getAttribute('data-setup');
    if (left !== null) board.setAttribute('data-setup', left);
  }

  function reread() {
    var mine = ++turn;
    window.fetch('/pane/tiles', { credentials: 'same-origin' }).then(function (res) {
      if (res.redirected || res.status !== 200) return null;
      return res.text();
    }).then(function (html) {
      if (html === null || mine !== turn) return;
      var next = new DOMParser().parseFromString(html, 'text/html').querySelector('.stx__body.bd');
      if (!next) return;
      answered = Date.now();
      apply(next);
      setup();
      connections(MM.downloading.last());
    }).catch(function () { /* what is on show stands, and offline.js says so */ });
  }

  var checking = false;

  /* The services not asked lately are tested behind what is on show, one after another. The server
     answers a test that is not due again from what it kept. */
  function check() {
    if (!admin || checking) return;
    checking = true;
    var done = function () { checking = false; };
    MM.api.get('/api/panel/tiles/due').then(function (data) {
      return ((data && data.due) || []).reduce(function (before, service) {
        return before.then(function () {
          return MM.api.post('/api/settings/test/' + service + '?auto=1').then(reread, reread);
        });
      }, Promise.resolve());
    }).then(done, done);
  }

  function look() {
    if (admin) MM.panel.disks.read().then(drawDisks);
    drawDownloads(MM.downloading.last());
    MM.downloading.now();
  }

  D.addEventListener('mm:you-shown', function (e) {
    if (e.detail.group !== 'tiles') return;
    reread();
    look();
    check();
  });
  D.addEventListener('mm:disks-read', function (e) { drawDisks(e.detail.data); });
  D.addEventListener('mm:pool-read', function () { if (MM.panel.disks.data()) drawDisks(MM.panel.disks.data()); });
  MM.reach.watch(function () { connections(MM.downloading.last()); });

  keepParts(board);
  keepServer();
  setup();
  connections(MM.downloading.last());
  MM.downloading.subscribe(drawDownloads);
})();
