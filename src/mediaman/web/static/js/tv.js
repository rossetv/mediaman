/**
 * The TV's own page. Pairs this TV with a code, plays what its person sends it and answers the
 * remote's keys. Talks to /api/tv/device with the TV's token alone; no session, no account.
 *
 * ES5 and XMLHttpRequest only: the browsers of TVs from 2016 run it, so nothing of the app's
 * other scripts is used, and nothing is loaded from elsewhere.
 */
(function () {
  'use strict';

  var API = '/api/tv/device/';
  var KEPT = 'mm-tv';
  var KEPT_PLACE = 'mm-tv-place';
  var KEPT_RESUME = 'mm-tv-resume';
  var KEPT_VERSION = 'mm-tv-version';  // of the scripts this page last loaded itself anew for
  var KEPT_COUNTS = 'mm-tv-counts2';   // set once this TV's count of decoded sound has been seen to rise on a play sent as Dolby
  var KEPT_COUNTS_OLD = 'mm-tv-counts'; // set as well by surround sound sent as AAC, which proves nothing of Dolby
  var KEPT_FAILED = 'mm-tv-failed';    // the sorts of original video that did not play here, as "sort@ms"
  var FAILED_KEPT_MS = 7 * 24 * 3600 * 1000;  // a TV's browser is updated, and may play it then
  var MAX_CODES = 12;        // shown by themselves, with no key pressed
  var RESTARTED_MS = 8000;
  var LOST_AFTER = 8000;
  var LASTING_MS = 120000;     // out of reach this long, the TV's own network is worth a look
  var TOLD_GAP_MS = 10000;   // longer than any wait between polls: the page slept, and mediaman may have restarted
  var OVERLAY_MS = 4000;
  var CTL_OUT_MS = 300;      // that they take to go, as tv.css fades them (.ov.hide)
  var STALL_MS = 1500;
  var SEEK_WAIT_MS = 600;    // a seek within what the browser holds is over long before
  var LAND_QUIET_MS = 6000;  // a skip's jump holds black this long before a wait is put in words
  var DARK_MS = 250;         // as long as tv.css's fade to black before a skip's jump
  var DIP_MS = 400;          // as long as tv.css's fade back from black
  var NET_GRACE_MS = 1500;   // a falter as a film starts or goes on is not yet worth a word
  var PUT_AGAIN_MS = 1500;
  var GIVE_UP_MS = 4000;
  var BROKEN_MS = 45000;
  var PILL_OUT_MS = 600;     // as long as tv.css's fade of the wait's pill
  var CUT_GAP_MS = 5000;     // a film Plex stopped sending is started again at once, then this later, then twice as long,
  var CUT_GAP_MAX_MS = 30000; // up to this: well inside mediaman's limit on what a TV asks
  var LONG_HOLD_S = 2;       // played this long, a film back from a long wait for Plex shows under its pill
  var holdOver = false;      // OK pressed as it plays within that hold: it shows at once
  var CUT_OVER_S = 5;         // played this long since the stream was loaded anew, Plex is sending it again
  var CUT_MS = 180000;       // a film Plex stopped sending is tried again by itself this long, as Plex out of reach is
  var STARVED_MS = 9000;     // a native player that froze with nothing in hand never asks again for a segment that failed
  var SPEED_AHEAD_S = 2;     // less held than this as it stalls: the connection, not the picture
  var HEVC_PICTURE_MS = 8000; // an HEVC stream that has played this long with no picture is one this TV cannot show
  var ASK_MS = 95000;        // past mediaman's own deadline for a play, inside the 100 s of the proxy in front of it
  var STALLS_TO_CONVERT = 3; // an original that stalls this often within STALL_WINDOW_S of play plays converted
  var STALL_WINDOW_S = 60;   // seconds played between one stall and the next for them to count together
  // Why a play is not the original where the viewer's own settings say so: nothing fell back, so nothing is said.
  var KEPT_WHY = { too_big_to_level: 1, cannot_level: 1, image_subtitles: 1, subtitle_unreadable: 1, no_details: 1 };
  var COPY_WAIT_MS = 10000;  // an original that has come but shows nothing by then does not play here
  var PAUSED_DIM_MS = 300000;
  var IDLE_DIM_MS = 600000;
  var MOVE_MS = 60000;
  var LIT_MS = 500;
  var SKIPPED_MS = 3000;
  var READ_MS = 6000;        // the note of loud sounds unlevelled is two sentences: it stays to be read whole
  var STORE_MS = 2000;       // what the TV keeps of what plays is written no more often than this
  var LEAVE_MS = 450;        // the page before fades out for as long as tv.css takes, and a little more
  // A wait shown this long darkens the film and takes its middle. Until then the pill alone says
  // so: a dropped Wi-Fi or a stream filling again is over long before, and is not worth more.
  var WAIT_LONG_MS = 60000;
  var START_SLOW_MS = 15000; // a film still starting after this offers Stop
  var START_GIVE_UP_MS = 120000; // and is given up on after this
  var QUIET_MS = 30000;      // with no key for this long, the page may load itself anew
  var SHORT_END_S = 60;      // an end this far short of the film's length is a broken stream, not the end

  var body = document.body;
  var stage = document.getElementById('s');
  var leaving = document.getElementById('o');
  var notes = document.getElementById('k');
  var video = document.getElementById('v');
  var base = body.getAttribute('data-base') || (location.protocol + '//' + location.host);
  var version = body.getAttribute('data-v');

  // A TV sets its clock while the page runs. Date alone, where there is no other, never goes back.
  var latest = Date.now(), behind = 0;
  function now() {
    if (window.performance && performance.now) return performance.now();
    var at = Date.now();
    if (at < latest) behind += latest - at;
    latest = at;
    return at + behind;
  }

  /* ── words ── */

  function esc(text) {
    return String(text === null || text === undefined ? '' : text).replace(/[&<>"']/g, function (c) {
      return '&#' + c.charCodeAt(0) + ';';
    });
  }
  function initials(name, most) {
    var words = String(name === null || name === undefined ? '' : name).split(/\s+/), out = '';
    for (var i = 0; i < words.length && out.length < (most || 1); i++) if (words[i]) out += words[i].charAt(0).toUpperCase();
    return out || '?';
  }
  function clock(s) {
    s = Math.max(0, Math.floor(s || 0));
    var h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
    return (h ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (x < 10 ? '0' : '') + x;
  }
  function episode(of, name) {
    var parts = [];
    if (of.season !== null && of.season !== undefined) parts.push('S' + of.season);
    if (of.episode !== null && of.episode !== undefined) parts.push('E' + of.episode);
    if (name) parts.push(esc(name));
    return parts.join(' &middot; ');
  }
  function under(of) {
    return of.episode_title || of.season !== null && of.season !== undefined ?
      episode(of, of.episode_title) : esc(of.year);
  }

  /* ── QR code: byte mode, level M ── */

  // For each version from 1: codewords in all, per block for correction, and blocks.
  var QR_SIZES = [[26, 10, 1], [44, 16, 1], [70, 26, 1], [100, 18, 2], [134, 24, 2], [172, 16, 4],
    [196, 18, 4], [242, 22, 4], [292, 22, 5], [346, 26, 5]];
  var QR_ALIGN = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42],
    [6, 26, 46], [6, 28, 50]];

  function gfMultiply(a, b) {
    var product = 0;
    for (var i = 7; i >= 0; i--) {
      product = (product << 1) ^ ((product >>> 7) * 0x11d);
      product ^= ((b >>> i) & 1) * a;
    }
    return product;
  }

  function qrCorrection(data, degree) {
    var divisor = [], i, j, root = 1;
    for (i = 0; i < degree; i++) divisor.push(i === degree - 1 ? 1 : 0);
    for (i = 0; i < degree; i++) {
      for (j = 0; j < degree; j++) {
        divisor[j] = gfMultiply(divisor[j], root);
        if (j + 1 < degree) divisor[j] ^= divisor[j + 1];
      }
      root = gfMultiply(root, 2);
    }
    var rest = [];
    for (i = 0; i < degree; i++) rest.push(0);
    for (i = 0; i < data.length; i++) {
      var factor = data[i] ^ rest.shift();
      rest.push(0);
      for (j = 0; j < degree; j++) rest[j] ^= gfMultiply(divisor[j], factor);
    }
    return rest;
  }

  function qrCodewords(bytes, version) {
    var size = QR_SIZES[version - 1], blocks = size[2], perBlock = size[1];
    var room = size[0] - perBlock * blocks;
    var bits = [], i, j;
    function put(value, length) { for (var n = length - 1; n >= 0; n--) bits.push((value >>> n) & 1); }
    put(4, 4);
    put(bytes.length, version < 10 ? 8 : 16);
    for (i = 0; i < bytes.length; i++) put(bytes[i], 8);
    put(0, Math.min(4, room * 8 - bits.length));
    put(0, (8 - bits.length % 8) % 8);
    for (i = 0; bits.length < room * 8; i++) put(i % 2 ? 0x11 : 0xec, 8);
    var data = [];
    for (i = 0; i < bits.length; i += 8) {
      var word = 0;
      for (j = 0; j < 8; j++) word = word << 1 | bits[i + j];
      data.push(word);
    }
    // The later blocks are one longer where the data does not divide.
    var short = Math.floor(room / blocks), longer = room % blocks, parts = [], fixes = [], at = 0;
    for (i = 0; i < blocks; i++) {
      var part = data.slice(at, at += short + (i >= blocks - longer ? 1 : 0));
      parts.push(part);
      fixes.push(qrCorrection(part, perBlock));
    }
    var out = [];
    for (i = 0; i <= short; i++) for (j = 0; j < blocks; j++) if (i < parts[j].length) out.push(parts[j][i]);
    for (i = 0; i < perBlock; i++) for (j = 0; j < blocks; j++) out.push(fixes[j][i]);
    return out;
  }

  function qr(text) {
    var utf8 = unescape(encodeURIComponent(text)), bytes = [], i, j, k;
    for (i = 0; i < utf8.length; i++) bytes.push(utf8.charCodeAt(i));
    var version = 1;
    for (; version <= 10; version++) {
      var s = QR_SIZES[version - 1];
      if (12 + (version > 9 ? 8 : 0) + bytes.length * 8 <= (s[0] - s[1] * s[2]) * 8) break;
    }
    if (version > 10) return null;
    var n = 17 + version * 4, grid = [], fixed = [];
    for (i = 0; i < n; i++) {
      grid.push([]); fixed.push([]);
      for (j = 0; j < n; j++) { grid[i].push(0); fixed[i].push(false); }
    }
    function set(x, y, dark) { grid[y][x] = dark ? 1 : 0; fixed[y][x] = true; }
    function ring(d) { return Math.max(Math.abs(d[0]), Math.abs(d[1])); }
    function finder(x, y) {
      for (var dy = -4; dy <= 4; dy++) for (var dx = -4; dx <= 4; dx++) {
        if (x + dx < 0 || x + dx >= n || y + dy < 0 || y + dy >= n) continue;
        var r = ring([dx, dy]);
        set(x + dx, y + dy, r !== 2 && r !== 4);
      }
    }
    for (i = 0; i < n; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    finder(3, 3); finder(n - 4, 3); finder(3, n - 4);
    var align = QR_ALIGN[version - 1], last = align.length - 1;
    for (i = 0; i <= last; i++) for (j = 0; j <= last; j++) {
      if (!i && !j || !i && j === last || i === last && !j) continue;
      for (var ay = -2; ay <= 2; ay++) for (var ax = -2; ax <= 2; ax++) {
        set(align[i] + ax, align[j] + ay, ring([ax, ay]) !== 1);
      }
    }
    function format(mask) {
      // Level M is 0.
      var rest = mask;
      for (var f = 0; f < 10; f++) rest = (rest << 1) ^ ((rest >>> 9) * 0x537);
      var word = (mask << 10 | rest) ^ 0x5412;
      function bit(b) { return (word >>> b) & 1; }
      for (f = 0; f <= 5; f++) set(8, f, bit(f));
      set(8, 7, bit(6)); set(8, 8, bit(7)); set(7, 8, bit(8));
      for (f = 9; f < 15; f++) set(14 - f, 8, bit(f));
      for (f = 0; f < 8; f++) set(n - 1 - f, 8, bit(f));
      for (f = 8; f < 15; f++) set(8, n - 15 + f, bit(f));
      set(8, n - 8, 1);
    }
    format(0);
    if (version >= 7) {
      var left = version;
      for (i = 0; i < 12; i++) left = (left << 1) ^ ((left >>> 11) * 0x1f25);
      var about = version << 12 | left;
      for (i = 0; i < 18; i++) {
        var a = n - 11 + i % 3, b = Math.floor(i / 3);
        set(a, b, (about >>> i) & 1); set(b, a, (about >>> i) & 1);
      }
    }
    var words = qrCodewords(bytes, version), at = 0;
    for (var right = n - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (k = 0; k < n; k++) for (j = 0; j < 2; j++) {
        var x = right - j, y = ((right + 1) & 2) === 0 ? n - 1 - k : k;
        if (fixed[y][x] || at >= words.length * 8) continue;
        grid[y][x] = (words[at >>> 3] >>> (7 - (at & 7))) & 1;
        at++;
      }
    }
    function flip(m, px, py) {
      switch (m) {
        case 0: return (px + py) % 2;
        case 1: return py % 2;
        case 2: return px % 3;
        case 3: return (px + py) % 3;
        case 4: return (Math.floor(px / 3) + Math.floor(py / 2)) % 2;
        case 5: return px * py % 2 + px * py % 3;
        case 6: return (px * py % 2 + px * py % 3) % 2;
        default: return ((px + py) % 2 + px * py % 3) % 2;
      }
    }
    function masked(m) {
      for (var my = 0; my < n; my++) for (var mx = 0; mx < n; mx++) {
        if (!fixed[my][mx] && flip(m, mx, my) === 0) grid[my][mx] ^= 1;
      }
    }
    function penalty() {
      var bad = 0, dark = 0, lines = [], p, q;
      for (p = 0; p < n; p++) {
        var row = '', column = '';
        for (q = 0; q < n; q++) { row += grid[p][q]; column += grid[q][p]; dark += grid[p][q]; }
        lines.push(row, column);
      }
      for (p = 0; p < lines.length; p++) {
        var runs = lines[p].match(/0{5,}|1{5,}/g) || [];
        for (q = 0; q < runs.length; q++) bad += runs[q].length - 2;
        for (q = 0; q + 11 <= n; q++) {
          var piece = lines[p].substr(q, 11);
          if (piece === '10111010000' || piece === '00001011101') bad += 40;
        }
      }
      for (p = 1; p < n; p++) for (q = 1; q < n; q++) {
        var four = grid[p][q] + grid[p - 1][q] + grid[p][q - 1] + grid[p - 1][q - 1];
        if (four === 0 || four === 4) bad += 3;
      }
      return bad + Math.floor(Math.abs(dark * 20 / (n * n) - 10)) * 10;
    }
    var best = 0, least = Infinity;
    for (var m = 0; m < 8; m++) {
      masked(m); format(m);
      var worth = penalty();
      if (worth < least) { least = worth; best = m; }
      masked(m);
    }
    masked(best); format(best);
    return grid;
  }

  function qrPicture(text) {
    var rows = qr(text);
    if (!rows) return '';
    var d = '';
    for (var y = 0; y < rows.length; y++) for (var x = 0; x < rows.length; x++) {
      if (rows[y][x]) d += 'M' + (x + 4) + ' ' + (y + 4) + 'h1v1h-1z';
    }
    var side = rows.length + 8;
    return '<div class="qr" role="img" aria-label="QR code to pair this TV"><svg viewBox="0 0 ' + side + ' ' + side +
      '" shape-rendering="crispEdges" aria-hidden="true"><path d="' + d + '"/></svg></div>';
  }

  /* ── the server ── */

  // The poll tells core/reach.js how mediaman answers: nothing is asked beside it.
  window.MM.reach.listen();

  // `done` is given the answer's status (0 where there was none), its body and its Retry-After.
  function send(path, token, data, wait, done) {
    var xhr = new XMLHttpRequest(), over = false;
    function end() {
      if (over) return;
      over = true;
      clearTimeout(late);
      var answer = null;
      try { answer = JSON.parse(xhr.responseText); } catch (e) { answer = null; }
      var status = xhr.status;
      if (window.MM.reach.none(status, answer)) window.MM.reach.failed(); else window.MM.reach.answered();
      // A proxy's own page is not an answer; mediaman's own crash is bare words, and is one.
      if (!answer || typeof answer !== 'object') { answer = {}; status = status === 500 ? 500 : 0; }
      done(status, answer, status === 429 ? Number(xhr.getResponseHeader('Retry-After')) || 10 : 0);
    }
    // Some TVs have no xhr.timeout.
    var late = setTimeout(function () {
      if (over) return;
      over = true;
      xhr.abort();
      window.MM.reach.failed();
      done(0, {}, 0);
    }, wait);
    xhr.onreadystatechange = function () { if (xhr.readyState === 4) end(); };
    xhr.open('POST', API + path, true);
    xhr.setRequestHeader('Content-Type', 'application/json');
    xhr.setRequestHeader('X-TV-Token', token || 'new');
    xhr.send(JSON.stringify(data));
  }

  function remember(key, value) {
    try {
      if (value) localStorage.setItem(key, value);
      else localStorage.removeItem(key);
    } catch (e) { /* Kept for as long as the page is open. */ }
  }
  function remembered(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  /* ── what this TV is ── */

  var token = null;          // the paired TV's
  var pending = null;        // the code shown: {token, code, until, ranOut, match}
  var me = null;             // {name, owner, people, avatars}
  var play = null;           // as the last poll gave it
  var cutOff = null;         // whose film ended as this TV's token was refused
  var mode = 'boot';         // what the page shows while nothing plays
  var codes = 0;             // since the last key
  var waitUntil = 0;         // no new code before
  var heardAt = now();
  var away = false;
  var missedSince = 0;       // the first miss since mediaman last answered, or 0

  /* ── pairing ── */

  var asking = false;
  var pairings = 0;          // counts up as this TV is paired or unpairs itself
  var pairingInApp = false;  // whether the code shown was asked for in the app

  /* `ranOut`: whether the last code ended, or why it did where the poll says: 'wrong' or 'stopped'. */
  function newCode(ranOut) {
    if (asking) return;
    if (ranOut && codes >= MAX_CODES) { pending = null; mode = 'press'; show(); return; }
    asking = true;
    codes += 1;
    send('code', token, {}, 15000, function (status, got, retry) {
      asking = false;
      if (status === 200) {
        heard();
        // Left before it came, by Back, Unpair or a film: it is not shown, and not left to pair anyone.
        if (token && mode !== 'code') { send('code/drop', got.token, {}, 15000, function () {}); show(); return; }
        var old = pending;
        var fresh = pending = { token: got.token, code: got.code, until: now() + got.expires_in_s * 1000, ranOut: ranOut };
        waitUntil = 0;
        if (mode !== 'conn' && mode !== 'taken') mode = 'code';
        pollPending(fresh);
        if (old) pollOld(old, 0);
      } else {
        codes -= 1;
        if (pending && pending.until > now()) return;
        pending = null;
        waitUntil = now() + (retry || 5) * 1000;
        if (status === 429) { heard(); mode = 'slow'; } else missed(true);
        setTimeout(function () {
          if (!pending && (mode === 'slow' || mode === 'boot' || mode === 'code')) newCode(ranOut);
        }, (retry || 5) * 1000);
      }
      show();
    });
  }

  function pollOld(old, wait) {
    var of = pairings;
    setTimeout(function () {
      if (of !== pairings || now() >= old.until) return;
      send('poll', old.token, {}, 10000, function (status, got, retry) {
        if (of !== pairings || status === 404) return;
        if (status === 200 && got.state === 'ready') { paired(old, got); return; }
        if (status === 200 && got.state === 'joined') { joined(); return; }
        pollOld(old, retry ? retry * 1000 : got.poll_ms || 2000);
      });
    }, wait);
  }

  function pollPending(mine) {
    setTimeout(function () {
      if (pending !== mine) return;
      if (now() >= mine.until) { codeGone(); return; }
      send('poll', mine.token, {}, 10000, function (status, got, retry) {
        if (pending !== mine) return;
        if (status === 200) heard();
        if (status === 200 && got.state === 'ready') { paired(mine, got); return; }
        if (status === 200 && got.state === 'joined') { joined(); return; }
        if (status === 404) { codeGone(got && got.why); return; }
        // A number to type, once a phone that asks for one has opened the code.
        if (status === 200 && (got.match || '') !== (mine.match || '')) { mine.match = got.match; show(); }
        // Unpaired, or paired anew and about to be told so: the code is good either way.
        if (status === 200 && mode === 'boot' && !token) { mode = 'code'; show(); }
        if (status === 0 || status >= 500) missed(false);
        mine.gap = retry ? retry * 1000 : got.poll_ms;
        pollPending(mine);
      });
    }, mine.gap || 2000);
  }

  function codeGone(why) {
    pending = null;
    if (mode === 'code') newCode(why || true);
    else if (mode === 'boot' && !token) signedOut();
    show();
  }

  function paired(mine, got) {
    var from = cutOff || starter();
    var other = Boolean(from) && from !== got.owner;
    cutOff = null;
    pending = null;
    pairings += 1;
    token = mine.token;
    remember(KEPT, token);
    remember(KEPT_PLACE, null);
    keepResume(null);
    codes = 0;
    lastDone = 0;
    play = null;
    unload();
    mode = other ? 'taken' : 'conn';
    if (other) setTimeout(function () { if (mode === 'taken') { mode = 'conn'; show(); } }, 4000);
    loop += 1;
    pollSoon(got.poll_ms);
    take(got);
  }

  function joined() {
    pending = null;
    pairings += 1;
    codes = 0;
    tell();
    // The code stays until the poll says who joined, which their page is drawn with at once.
    if (play) show();
    else mode = 'conn';
  }

  /* ── the poll ── */

  var loop = 0, pollTimer = null, polling = false, again = false, polledAt = 0;
  var pollsSent = 0;         // one poll at a time: the answer taken in is to the poll sent last
  var forgot = false;        // the sorts the poll was told to forget are forgotten, and not yet said
  var toldDecodes = null;    // what mediaman was last told this TV decodes, and in which of its runs
  var lastDone = 0, active = false;
  var plain = false;         // the poll is sent nothing this mediaman does not take
  var heldRefused = false;   // the last poll, sent with `held`, was refused

  function heard() {
    heardAt = now();
    away = false;
    missedSince = 0;
  }
  function missed(always) {
    if (!missedSince) missedSince = now();
    if (always || now() - heardAt > LOST_AFTER) away = true;
    show();
  }

  function pollSoon(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, ms);
  }
  /* Tell the server now, though never twice in half a second. */
  function tell() {
    if (polling) again = true;
    else if (token) pollSoon(Math.max(0, polledAt + 500 - now()));
  }

  function poll() {
    if (!token || polling) return;
    var mine = loop;
    var data = { ack: lastDone, active: active };
    if (!plain) data.held = { resume: resumable && resumable.mark || '', me: keptMe ? keptMe.mark : '', play: keptPlay ? keptPlay.mark : '' };
    // Told once, and again as it changes, or as mediaman may have restarted and forgotten it: a
    // poll that failed, or an answer from another run.
    var can = decodes(), canSaid = JSON.stringify(can);
    if (forgot || canSaid + ' ' + boot !== toldDecodes || now() - polledAt > TOLD_GAP_MS) data.decodes = can;
    if (forgot) data.forgot = true;
    if (play && play.url && loaded === play.play_id) try { data.report = report(); } catch (e) { /* Nothing to report. */ }
    else if (letGo && letGo.held && letGo.report) data.report = letGo.report;
    active = false;
    polling = true;
    polledAt = now();
    pollsSent += 1;
    var sentAt = polledAt;
    send('poll', token, data, 10000, function (status, got, retry) {
      polling = false;
      // Answered by the run of mediaman the stream broke under: a new run is a restart, not Plex.
      if (status === 200 && cutSeen && sentAt >= cutSeen) { if (got.boot === boot) cutAt = cutSeen; cutSeen = 0; }
      else if (status !== 200 && status !== 429) cutAt = cutSeen = 0;
      if (mine !== loop || !token) { if (token) pollSoon(1000); return; }
      if (status === 404 && got.error === 'not_found') { heard(); refused(); return; }
      // A mediaman rolled back to before the poll took `held` refuses it: refused twice in a row,
      // as one refusal may be for something else, it is sent no more.
      if (status === 422 && data.held) {
        if (heldRefused) plain = true;
        heldRefused = true;
        if (data.active) active = true;
        pollSoon(0);
        return;
      }
      heldRefused = false;
      if (status !== 200) {
        toldDecodes = null;
        if (data.active) active = true;
        pollSoon(retry ? retry * 1000 : 2000);
        if (status === 429) heard(); else missed(false);
        return;
      }
      var wasAway = now() - heardAt > LOST_AFTER;
      if (data.forgot) forgot = false;
      if (data.decodes) toldDecodes = canSaid + ' ' + got.boot;
      // A new run of mediaman, which may pick a stream for this TV at once, is told it soon.
      else if (toldDecodes !== canSaid + ' ' + got.boot) again = true;
      heard();
      // First, so that nothing a TV's browser throws below ends the polling.
      pollSoon(again ? 500 : got.poll_ms || 3000);
      again = false;
      take(got, wasAway);
    });
  }

  function refused() {
    token = null;
    loop += 1;
    cutOff = starter();
    play = null;
    unload();
    if (pending && pending.until > now()) { if (mode !== 'code') mode = 'boot'; } else signedOut();
    show();
  }

  function signedOut() {
    token = cutOff = null;
    me = null;
    remember(KEPT, null);
    remember(KEPT_PLACE, null);
    keepResume(null);
    mode = 'out';
  }

  var boot;                  // which run of mediaman last answered
  var playRun = null;        // which run of it gave what plays
  var endedWith = null;      // what played as it restarted

  function restarted(was) {
    endedWith = was;
    mode = 'restarted';
    setTimeout(function () {
      if (mode === 'restarted' && endedWith === was) { mode = 'idle'; show(); }
    }, RESTARTED_MS);
  }

  /* The answer whole: the parts it left out put back from what the TV holds, with the mark they came with. */
  var keptMe = null, keptPlay = null;   // {mark, text}
  var ME = ['name', 'people', 'avatars', 'viewer', 'admin', 'hdr_surround'];
  function filled(got) {
    var marks = got.held || {}, i, name, part;
    if ('people' in got) {
      part = {};
      for (i = 0; i < ME.length; i++) part[ME[i]] = got[ME[i]];
      keptMe = marks.me ? { mark: marks.me, text: JSON.stringify(part) } : null;
    } else if (keptMe && keptMe.mark === marks.me) {
      part = JSON.parse(keptMe.text);
      for (name in part) got[name] = part[name];
    } else keptMe = null;
    if (!got.play) return;
    if ('rating_key' in got.play) keptPlay = marks.play ? { mark: marks.play, text: JSON.stringify(got.play) } : null;
    else if (keptPlay && keptPlay.mark === marks.play) {
      part = JSON.parse(keptPlay.text);
      for (name in part) if (!(name in got.play)) got.play[name] = part[name];
    } else keptPlay = null;
  }

  function take(got, wasAway) {
    filled(got);
    me = { name: got.name, owner: got.owner, people: got.people || [], avatars: got.avatars || {}, viewer: got.viewer || null, admin: got.admin === true, hdr_surround: got.hdr_surround !== false };
    // Original was picked for this TV: the sort it names, or every sort, is tried as it is
    // again, and the next poll says it was forgotten.
    if (got.forget_failed) {
      var kind = got.forget_failed;
      keepFailures(kind === true ? [] : keptFailures().filter(function (entry) { return entry.split('@')[0] !== kind; }));
      forgot = true;
    }
    if (mode === 'boot') mode = 'idle';
    if (letGo) got = stillLetGo(got);
    var was = play;
    var lost = lostPlay(was, got, wasAway);
    var at = lost && was && loaded === was.play_id ? position() : lastPlace({ play_id: lost && lost.id, start_s: null });
    var paused = was ? !wanted : lost && lost.paused;
    var anew = Boolean(was && playRun) && playRun !== got.boot;
    // No play, from another run of mediaman than the one that gave this one, is not known yet, not stopped: the
    // film stays as it is while mediaman is asked to go on with it.
    var unsure = !got.play && was && anew && (lost || resuming === got.boot) && loaded === was.play_id && (onOld || holds());
    if (unsure) playOut();
    else {
      if (lost && was && loaded === was.play_id) still();
      if (got.play && (mode === 'resuming' || (boot && boot !== got.boot))) pickUpKey = got.play.rating_key;
      playing(got.play, anew);
      playRun = got.play ? got.boot : null;
    }
    if (lost) resume(lost, at, paused, got.boot, Boolean(was));
    else if (was && !got.play && boot !== got.boot) restarted(was);
    var ticket = 'resume' in got ? got.resume : resumable && got.play && resumable.id === got.play.play_id ? resumable.ticket : null;
    var mark = 'resume' in got ? (got.held || {}).resume || '' : resumable && resumable.mark;
    if (!lost && resuming !== got.boot) keepResume(got.play && ticket ? { ticket: ticket, mark: mark, id: got.play.play_id, boot: got.boot, title: got.play.title } : null);
    boot = got.boot;
    obey(got.commands || []);
    show();
    hook('poll', got);
    renew(got);
  }

  /* Once nothing plays, no key has been pressed for a while and the app has nothing open, the page loads what is new.
   A page that comes back from a cache is not loaded again for the same version. */
  function renew(got) {
    if (!version || !got.v || got.v === version || got.play || mode !== 'idle' || shown !== 'idle') return;
    if (letGo || now() - keyAt < QUIET_MS || held()) return;
    if (remembered(KEPT_VERSION) === got.v) return;
    remember(KEPT_VERSION, got.v);
    hook('reload');
    location.reload();
  }

  /* A film stopped through a long wait while mediaman could not be told: mediaman is told where it got to, and that it stopped, once it answers. */
  var letGo = null;          // {id, report, held, asking, play}

  function letItGo() {
    var at = null;
    if (loaded === play.play_id || cutAt) try { at = report(); at.state = 'paused'; } catch (e) { at = null; }
    letGo = { id: play.play_id, report: at, held: false, asking: false, play: play };
    play = null;
    unload();
    pickingUp = false;
    mode = 'idle';
  }
  function stillLetGo(got) {
    var kept = keptResume();
    if (kept && kept.id === letGo.id) forgetResume();
    if (!got.play || got.play.play_id !== letGo.id) {
      letGo = null;
      return got;
    }
    // Where it got to goes with the next poll, while mediaman is known to hold it; then the stop.
    if (!letGo.held && letGo.report) { letGo.held = true; tell(); }
    else if (!letGo.asking) {
      var mine = letGo;
      mine.asking = true;
      send('ask', token, { play_id: mine.id, what: 'stop' }, 10000, function (status) {
        mine.asking = false;
        if (status !== 200) return;
        tell();
        // Stopped where mediaman was told it got to: a title beneath shows that place.
        hook('end', mine.play);
      });
    }
    got.play = got.resume = null;
    return got;
  }

  /* ── going on after mediaman, or the TV's network, dropped out ── */

  var resumable = null;      // {ticket, mark, id, boot, title, paused}: the server's word that what plays may go on
  var resuming = null;       // the run of mediaman asked to go on, until it answers
  var resumingFrom = false;  // whether mediaman restarted, rather than the network dropped out
  var askAgain = null;       // the pick-up mediaman did not answer, asked again as it next answers
  var pickingUp = false;     // the film that was lost goes on over its own last picture, until it plays
  var pickUpKey = null;      // the title picked up, whose start is never given up on, until it plays

  var storedAt = 0;

  function keepResume(kept) {
    var was = resumable, at = now();
    if (document.hidden) kept = null;
    if (kept) kept.paused = !wanted;
    var changed = !was !== !kept || Boolean(kept) && (was.id !== kept.id || was.boot !== kept.boot || was.paused !== kept.paused);
    resumable = kept;
    // A TV's storage is slow to write: as what it holds changes, and its ticket as often as its
    // place, which mediaman holds a pick-up close to.
    if (changed || (kept && at - storedAt > STORE_MS)) {
      storedAt = at;
      remember(KEPT_RESUME, kept && JSON.stringify(kept));
    }
  }
  function forgetResume() {
    resumable = null;
    remember(KEPT_RESUME, null);
  }
  /* A page put away, as the TV goes to standby or another app is opened, was left on purpose: what
     played may have gone to a phone meanwhile, so it is not picked up as the TV comes back. A restart
     or a dropped network while the page is on screen keeps it. */
  document.addEventListener('visibilitychange', function () { if (document.hidden) forgetResume(); });
  if (window.addEventListener) window.addEventListener('pagehide', forgetResume);

  function keptResume() {
    if (resumable) return resumable;
    try { return JSON.parse(remembered(KEPT_RESUME) || 'null'); } catch (e) { return null; }
  }

  /* What played and was lost, where it is to go on: mediaman restarted, or the network dropped out
   for longer than mediaman holds a play. */
  function lostPlay(was, got, wasAway) {
    var kept = keptResume();
    if (got.play || !kept || !kept.ticket || resuming === got.boot) return null;
    if (was && was.play_id !== kept.id) return null;
    if (askAgain === kept) return kept;
    return kept.boot !== got.boot || (was && wasAway) ? kept : null;
  }

  /* `seen`: whether this page was showing the film as it was lost. One opened afresh has nothing to
     tell of a pick-up that was refused. */
  function resume(kept, at, paused, run, seen) {
    endedWith = { title: kept.title, state: 'playing' };
    resuming = run;
    resumingFrom = kept.boot !== run;
    pickingUp = seen || (pickingUp && askAgain === kept);
    mode = 'resuming';
    // A new run of mediaman may not yet know what this TV decodes, and picks a stream now.
    var wish = { play_id: kept.id, what: 'resume', ticket: kept.ticket, paused: Boolean(paused), decodes: decodes() };
    if (at) wish.position_s = Math.max(0, at);
    send('ask', token, wish, ASK_MS, function (status) {
      if (mode !== 'resuming') return;
      askAgain = null;
      if (status === 200) { tell(); return; }
      // Only mediaman's own no ends the pick-up: a proxy's error, a lost answer or a busy Plex do not.
      if (!status || status === 429 || status >= 500) {
        resuming = null;
        resumable = askAgain = kept;
        return;
      }
      forgetResume();
      resuming = null;
      pickingUp = false;
      if (onOld) playing(null);
      if (resumingFrom && seen) restarted(endedWith); else mode = 'idle';
      show();
    });
  }

  /* ── what is to play ── */

  var asked = null;          // the play a key or the countdown has asked to go on from
  var askNote = '';
  var stopping = '';         // words over a film that was stopped, until the server ends it
  var stopSent = false;      // a stop asked for, neither refused nor unanswered
  var endsAt = 0;            // of the countdown
  var heldCount = null;      // the play whose countdown a Pause held
  var pauseNext = false;     // Pause pressed for a play still to come
  var tries = 0;             // of a play whose stream ended under it, by itself
  var triedPlay = null;
  // Plex out of reach is asked again by itself, further apart each time, for about three minutes,
  // until someone presses a key. Each try that fails is a new play: they are counted till one plays.
  // A start whose stream never came is asked again the first few of those times, as each try waits on its stream.
  var RETRY_S = [5, 10, 20, 40, 40, 40];
  var START_RETRIES = 3;
  var refusedOf = null;      // the play whose stream mediaman refused, which asking again would not change
  var retries = 0, retryTimer = null, retryStopped = false;
  var retryOf = null;        // the play the last try was asked for: the play after it is that try
  var retryHeard = 0;        // when that try's ask was answered, Infinity once a poll sent after it still found its play
  var lostChange = null;     // the play picked up without the change of tracks a restart lost, and its words, till said
  var UNCHANGED = {          // the words, and the picture before them
    subtitles: ['Subtitles weren’t changed. Try again.', 'subs'],
    audio: ['Audio wasn’t changed. Try again.', 'audio'],
    subtitles_audio: ['Subtitles and audio weren’t changed. Try again.', 'subs'],
    quality: ['Quality wasn’t changed. Try again.', 'quality']
  };

  /* `anew`: it comes from another run of mediaman than what played. */
  function playing(next, anew) {
    var was = play, kept = false;
    play = next;
    if (!next) {
      pickUpKey = null;
      cutAt = cutSeen = cutTries = goneHeard = 0;
      goneOf = null;
      clearTimeout(againTimer);
      againTimer = null;
      if (was) {
        unload(); dropLettered();
        if (mode !== 'conn' && mode !== 'code' && mode !== 'taken') mode = 'idle';
        // A code for pairing another person, good while a film played over it, is not left behind
        // once that film ends on the idle page.
        if (mode === 'idle' && token && pending) { send('code/drop', pending.token, {}, 15000, function () {}); pending = null; }
        hook('end', was);
      }
      asked = null;
      pauseNext = false;
      retriesOver();
      return;
    }
    if (mode === 'conn' || mode === 'unpair' || mode === 'taken' || mode === 'code' || mode === 'restarted' || mode === 'resuming') mode = 'idle';
    resuming = askAgain = null;
    if (!was) cameFrom(next);
    if (!was || was.play_id !== next.play_id) {
      if (!was || was.play_id !== retryOf || was.rating_key !== next.rating_key) retriesOver();
      if (!was || was.rating_key !== next.rating_key) { cutAt = cutSeen = cutTries = 0; clearTimeout(againTimer); againTimer = null; }
      // The play a step brings goes on over the film's last picture, saying nothing.
      // The new play's first poll may not carry its `adapt` yet: only one that names another run is not the step's.
      quietOf = was && stepping && stepping.id === was.play_id && was.rating_key === next.rating_key &&
        now() - stepping.at < STEP_QUIET_MS && (!next.adapt || next.adapt.run === stepping.run) ? next.play_id : null;
      stepping = null;
      // Started again by a new run of mediaman, the film plays on from what the TV holds of it, which
      // gives the new stream that long to come.
      kept = anew && was && loaded === was.play_id && was.rating_key === next.rating_key && next.url && (onOld || holds());
      if (kept) {
        playOut();
        loaded = next.play_id;
      } else {
        if (quietOf && loaded === was.play_id) still();
        unload();
        rouse();
      }
      asked = null;
      lostChange = UNCHANGED[next.unchanged] ? { play: next.play_id, said: UNCHANGED[next.unchanged] } : null;
      askNote = stopping = '';
      if (!kept) wanted = !next.paused && !pauseNext;
      pauseNext = false;
      counted = next.played_s || 0;
      breaks = 0;
      starvedAgain = false;
      waitWhy = '';
      skipped = {};
      upCard = null;
      goingBack = null;
      loudSaid = false;
      hook('start', next);
    }
    endsAt = next.upnext_in_s === null || next.upnext_in_s === undefined || heldCount === next.play_id ? 0 : now() + next.upnext_in_s * 1000;
    // Nothing is passed over by itself, a count over the credits included.
    if (upCard && next.missing) upCard.until = 0;
    if (kept) takeLettered();
    // Over once the new play has come, or a poll sent after the yes still finds the old one.
    if (goneOf && (next.play_id !== goneOf || goneHeard && polledAt > goneHeard)) goneOf = null;
    var goneAgain = next.state === 'failed' && next.error === 'gone' && triedPlay !== next.play_id && tries < 2;
    // The film goes on, so its last picture is held, and its place, before the video is let go.
    if (goneAgain && begunOf === next.play_id) {
      place = position();
      // Loaded anew and not playing yet, the video has no picture, and the one before is held already.
      if (ready) still();
      goneOf = next.play_id;
      goneHeard = 0;
      // Not for a paused film: a cut is given up on in time, and only playing ends it.
      if (wanted && !cutAt) cutAt = now();
    }
    if (next.url && loaded !== next.play_id) load(lastPlace(next));
    else if (!next.url && loaded) unload();
    else if (reloadDue) { reloadDue = false; load(position()); }
    else if (was && loaded === next.play_id && lettering(was) !== lettering(next)) takeLettered();
    if (ranOut === next.play_id && next.state === 'upnext' && endsAt && asked !== next.play_id && now() >= autoAt) ask('auto');
    if (goneAgain) {
      triedPlay = next.play_id;
      tries += 1;
      ask('again', true);
    }
    if (retryHeard && next.play_id === retryOf && polledAt > retryHeard) retryHeard = Infinity;
    if (retrying() && retries < retryCap() && !retryTimer && asked !== next.play_id) retryTimer = setTimeout(retryPlex, RETRY_S[retries] * 1000);
    sayLoud();
  }

  function retryCap() {
    if (play.error === 'unreachable') return RETRY_S.length;
    return play.error === 'not_coming' && refusedOf !== play.play_id ? START_RETRIES : 0;
  }
  function retrying() {
    if (!play || play.state !== 'failed' || retryStopped) return false;
    if (askNote && askNote !== WHY.unreachable && askNote !== WHY.silent) return false;
    // The last try still tries till the play it brings has come, failed.
    return retries < retryCap() || retryOf === play.play_id && retryHeard !== Infinity;
  }
  function retryPlex() {
    retryTimer = null;
    if (!retrying() || retries >= retryCap()) return;
    retries += 1;
    retryOf = play.play_id;
    retryHeard = 0;
    ask('again', true);
  }
  function retriesOver(stopped) {
    clearTimeout(retryTimer);
    retryTimer = null;
    if (stopped) { retryStopped = true; return; }
    retries = 0;
    retryStopped = false;
    retryOf = null;
    retryHeard = 0;
  }

  /* Said once, over the film, while its sound stays unlevelled; none is known till it streams.
     It waits for another note to go, as there is room for one. A server that cannot level at all
     says so in Settings, and not over every film. */
  function sayLoud() {
    if (!play) return;
    var broken = play.loud === 'failed' || (play.loud === 'unavailable' && play.loud_available === true);
    if (!broken) {
      if (play.loud) loudSaid = false;
      return;
    }
    var node = document.getElementById('sk');
    if (loudSaid || !ready || !node || node.className === 'sk on') return;
    loudSaid = note(LOUD_BROKEN, undefined, undefined, glyph('audio'), READ_MS);
  }

  function lastPlace(of) {
    var kept = (remembered(KEPT_PLACE) || '').split(' ');
    return kept[0] === of.play_id && Number(kept[1]) || of.start_s;
  }

  function ask(what, byItself) {
    if (!play) return;
    var id = play.play_id;
    var stop = what === 'stop';
    asked = stop || what === 'cancel' || what === 'hold' ? null : id;
    if (what !== 'auto') askNote = '';
    pauseNext = false;
    if (stop) {
      stopSent = true;
      stopping = 'Stopping';
      if (loaded) hold();
    }
    var wish = { play_id: id, what: what };
    if (what === 'again') wish.paused = Boolean(byItself) && !wanted;
    // Where it stopped, which the last poll may be seconds behind: the place the title then offers.
    // With nothing loaded, as Plex is waited for, it is the place kept.
    if (stop && play.url) try { wish.report = report(); wish.report.state = 'paused'; } catch (e) { /* Nothing to report. */ }
    if (convertedOf === id) wish.decodes = decodes();
    var wait = stop ? 10000 : ASK_MS;
    send('ask', token, wish, wait, function answered(status, got) {
      // A mediaman rolled back to before a Stop said where it stopped refuses that: asked again without.
      if (status === 422 && wish.report) { delete wish.report; send('ask', token, wish, wait, answered); return; }
      var same = play && play.play_id === id;
      if (retryOf === id && !retryHeard) retryHeard = now();
      if (byItself && goneOf === id) {
        if (status === 200) goneHeard = now();
        else goneOf = null;
      }
      // Gone on from credits counted down here, it waits for the next episode, not their card.
      if (asked === id && !(status === 200 && ranOut === id)) asked = null;
      if (what === 'auto') autoAt = now() + 5000;
      // What was to come paused does not.
      if (status !== 200) pauseNext = false;
      if (stop && status !== 200) stopSent = false;
      // Of the run before a restart: once mediaman answers the Stop, no poll will end it, and it is not picked up again.
      if (stop && same && onOld && playRun !== boot && (status === 200 || status >= 400 && status < 500)) { forgetResume(); playing(null); }
      // The countdown is held here whether or not mediaman heard of it.
      if (same && what !== 'hold' && status !== 200 && got.error !== 'stale') {
        askNote = status ? WHY[got.error] || WHY.refused : WHY.silent;
        if (stopping && (!status || status >= 500)) stopping = (status ? 'That didn’t work.' : 'mediaman didn’t answer.') + ' Press Stop again.';
      }
      if (waitAsk === id) {
        waitAsk = null;
        if (status === 200) waitWhy = '';
        else if (got.error === 'unreachable') waitWhy = 'mediaman couldn’t reach Plex';
        else if (!status || status >= 500) waitWhy = status ? 'Something went wrong' : 'mediaman didn’t answer';
        else if (same) broken = true;
      }
      tell();
      show();
    });
    show();
  }
  var autoAt = 0;

  function obey(commands) {
    var did = false;
    for (var i = 0; i < commands.length; i++) {
      var c = commands[i];
      if (c.id <= lastDone) continue;
      lastDone = c.id;
      did = true;
      if (!play || loaded !== play.play_id) continue;
      try { carryOut(c); } catch (e) { /* This browser cannot. */ }
    }
    if (did) { rouse(); tell(); }
  }
  function carryOut(c) {
    if (c.kind === 'play') go();
    else if (c.kind === 'pause') hold();
    else if (c.kind === 'seek') seekAsked(c.position_s);
    else if (c.kind === 'volume') setVolume(c.level);
    else if (c.kind === 'mute') { unhush(); video.muted = c.muted; }
  }

  /* ── the video ── */

  var loaded = null;         // the play whose stream the video has
  var hls = null;
  var byHls = null;          // whether hls.js plays, once it is known
  var wanted = true;         // whether it is to play, rather than be paused
  var ready = false;
  var there = false;         // at its place
  var place = 0;
  var puts = 0, putAt = 0;   // times it was put there, and when last
  var begunThere = false;    // whether it has played since it was first put there
  var blocked = false;       // the browser wants a key first
  var hushed = false;        // muted by the page itself, so that the browser let it start: sound comes at a key
  var counted = 0;           // seconds played
  var stalled = false;
  var nudges = 0;            // steps on given a stream that froze with plenty in hand, since it was loaded
  var keptAt = 0;
  var movedAt = 0, lastTime = 0, lastTick = now();
  var loadedAt = 0, countedAtLoad = 0;   // when the stream was loaded, and what had played by then
  var breaks = 0, reloadDue = false, broken = false, overAt = null;
  var starvedAgain = false;  // whether the stream was loaded anew as it starved, and has not played a minute since
  var falteredAt = 0;
  var canVolume = null;
  var loudSaid = false;
  var LOUD_BROKEN = 'Reduce loud sounds isn’t working on this video. The sound plays as normal.';

  function native() {
    return Boolean(video.canPlayType && (video.canPlayType('application/vnd.apple.mpegurl') || video.canPlayType('application/x-mpegURL')));
  }
  function sources() {
    var M = window.MediaSource || window.WebKitMediaSource;
    return Boolean(M && M.isTypeSupported && M.isTypeSupported('video/mp4; codecs="avc1.42E01E,mp4a.40.2"'));
  }

  /* What the browser says it decodes of the video Plex can send as it is, less the sorts that did
     not play here. hls.js makes MP4 of MPEG-TS itself: of HEVC too from 1.6, and of H.264 alone before. */
  var decodable = null, decodableNatively = null, decodableHls = null;
  function hlsDemuxesHevc() {
    var v = /^(\d+)\.(\d+)/.exec((window.Hls && window.Hls.version) || '');
    return Boolean(v) && (Number(v[1]) > 1 || Number(v[2]) >= 6);
  }
  function decodes() {
    var own = byHls === null ? native() : !byHls;
    // hls.js comes after the first poll: what it demuxes is told once it has.
    var hlsHevc = !own && hlsDemuxesHevc();
    if (decodableNatively !== own || decodableHls !== hlsHevc) {
      var M = window.MediaSource || window.WebKitMediaSource;
      var can = function (container, codecs) {
        return codecs.some(function (codec) {
          var type = 'video/' + container + '; codecs="' + codec + '"';
          try { return own ? Boolean(video.canPlayType(type)) : Boolean(M && M.isTypeSupported && M.isTypeSupported(type)); } catch (e) { return false; }
        });
      };
      var sound = function (codec) {
        var type = 'audio/mp4; codecs="' + codec + '"';
        try { return own ? Boolean(video.canPlayType(type)) : Boolean(M && M.isTypeSupported && M.isTypeSupported(type)); } catch (e) { return false; }
      };
      var hevc = function (profile) { return ['hvc1.' + profile, 'hev1.' + profile]; };
      var high = function (query) { return Boolean(window.matchMedia && window.matchMedia(query).matches); };
      var level = 41;
      [[42, '2A'], [51, '33'], [52, '34']].some(function (step) {
        if (!can('mp4', ['avc1.6400' + step[1]])) return true;
        level = step[0];
        return false;
      });
      var main10 = can('mp4', hevc('2.4.L120.90'));
      var hdr = high('(dynamic-range: high)') || high('(video-dynamic-range: high)');
      // A browser before Chrome 98, as on LG's webOS, matches neither: a TV that decodes Main 10 is
      // taken for HDR, and an HDR copy that fails is told as failed and plays converted.
      if (!hdr && !high('(dynamic-range: standard)')) hdr = main10;
      decodable = {
        h264_level: level,
        hevc_ts: own ? can('mp2t', hevc('1.6.L120.90')) : hlsHevc && can('mp4', hevc('1.6.L120.90')),
        hevc_mp4: can('mp4', hevc('1.6.L120.90')),
        main10: main10,
        uhd: can('mp4', hevc('2.4.L153.90')),
        hdr: hdr,
        dv5: can('mp4', ['dvh1.05.06', 'dvhe.05.06']),
        // hls.js cannot take Dolby sound out of MPEG-TS, so it plays it in MP4 alone.
        ac3: own && sound('ac-3'),
        eac3: own && sound('ec-3'),
        eac3_fmp4: sound('ec-3'),
      };
      decodableNatively = own;
      decodableHls = hlsHevc;
    }
    var out = { failed: failedCopies().filter(function (kind) { return kind !== SURROUND; }) };
    if (onceFailed && asked === onceFailed.play && out.failed.indexOf(onceFailed.kind) < 0) out.failed.push(onceFailed.kind);
    for (var name in decodable) out[name] = decodable[name];
    if (me && !me.hdr_surround) out.hdr = out.dv5 = out.ac3 = out.eac3 = out.eac3_fmp4 = false;
    if (keptFailures().some(function (entry) { return entry.split('@')[0] === SURROUND; })) out.ac3 = out.eac3 = out.eac3_fmp4 = false;
    if (DRAWS_TEXT) out.text_subtitles = true;
    return out;
  }
  function failedCopies() {
    return keptFailures().map(function (entry) { return entry.split('@')[0]; });
  }
  var failedKept = null;     // as stored, read once
  function keptFailures() {
    if (failedKept === null) {
      failedKept = remembered(KEPT_FAILED) || '';
      // Stereo kept on the old proof stays till it runs out: the TV may truly play no Dolby.
      if (remembered(KEPT_COUNTS_OLD)) remember(KEPT_COUNTS_OLD, null);
    }
    return failedKept.split(' ').filter(function (entry) {
      var at = Number(entry.split('@')[1]);
      return entry && !isNaN(at) && now() - at < FAILED_KEPT_MS;
    });
  }
  function keepFailures(kept) {
    failedKept = kept.slice(-32).join(' ');
    remember(KEPT_FAILED, failedKept);
  }

  /* An original whose picture this browser cannot decode plays converted, once; the TV keeps that this
   sort of video did not play. One that played a while was no fault of its sort. */
  var convertedOf = null;
  var fellBackOf = {};       // the titles whose original failed here: whichever converted play of one runs says so
  var fellBackSaid = {};     // the titles whose failed original was said, once for all their plays
  var stallsOf = null, stallsCount = 0, stallsAt = 0;   // the stalls of one play's original, and when the last was
  var jumped = false;        // the film's place moved on its own account (a seek) and has not played on since
  var convertedSaid = null;  // the play whose converted stream stood in for its original
  var onceFailed = null;     // {play, kind}: a sort told as failed with the one ask that converts the play, and never kept
  function copyFailed(suspected) {
    if (!play || !play.copied || convertedOf === play.play_id || (counted - countedAtLoad > 30 && suspected !== 'stalls')) return false;
    convertedOf = play.play_id;
    fellBackOf[play.rating_key] = true;
    delete fellBackSaid[play.rating_key];
    var kind = play.copied;
    // Only suspected, or of a picture that showed here, it converts this play alone.
    if (suspected || playedOf === play.play_id) onceFailed = { play: play.play_id, kind: kind };
    else keepFailures(keptFailures().filter(function (entry) { return entry.split('@')[0] !== kind; }).concat(kind + '@' + now()));
    ask('again', true);
    return true;
  }
  /* A copy whose picture plays with none of its sound decoded: its Dolby sound is not played here,
     so this play, and the next ones for a while, are asked for with stereo. Browsers with no count of
     it are left as they are, as are TVs whose count has not been seen to rise on surround sound: a
     TV that counts stereo but hands Dolby to a soundbar may not count it. */
  var SURROUND = 'surround';
  /* Whether the sound sent is Dolby surround as the file holds it: converted surround, or a play from a
   mediaman that does not say what it sends, proves nothing of a count of Dolby. */
  function surroundPlay() {
    if (play.sound_copied !== 'ac3' && play.sound_copied !== 'eac3') return false;
    var list = play.audio_tracks || [];
    for (var i = 0; i < list.length; i++) {
      if (play.audio !== undefined ? String(play.audio) === String(list[i].id) : list[i].selected) return list[i].channels > 2;
    }
    return false;
  }
  function surroundFailed() {
    var decoded = video.webkitAudioDecodedByteCount;
    if (decoded > 0 && play && surroundPlay() && !remembered(KEPT_COUNTS)) remember(KEPT_COUNTS, '1');
    if (!remembered(KEPT_COUNTS)) return;
    if (!play || convertedOf === play.play_id || decoded !== 0 || counted - countedAtLoad < 5) return;
    var told = decodes();
    if (!(told.ac3 || told.eac3 || told.eac3_fmp4)) return;
    convertedOf = play.play_id;
    keepFailures(keptFailures().filter(function (entry) { return entry.split('@')[0] !== SURROUND; }).concat(SURROUND + '@' + now()));
    ask('again', true);
  }
  var playedOf = null;
  function copyPlays() {
    if (!play || !play.copied || playedOf === play.play_id) return;
    playedOf = play.play_id;
    var kind = play.copied;
    var kept = keptFailures();
    var left = kept.filter(function (entry) { return entry.split('@')[0] !== kind; });
    if (left.length !== kept.length) keepFailures(left);
  }
  function frames() {
    return video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality().totalVideoFrames : video.videoWidth;
  }
  /* What a browser gives of a picture it cannot decode: an error of decoding, or of the format
     once the stream's own was read. Before, a native player says the same of a playlist that
     did not come. */
  var described = null;      // the play whose stream's metadata the video has read
  var describedAt = 0;       // when it last read it
  function undecodable() {
    var code = video.error && video.error.code;
    if (code === 3) return true;
    // A native player says the same of segments that stopped coming: a format that played here, as
    // it waited, or before a break, or before Plex stopped sending it, or with its picture shown,
    // was refused for its network.
    var played = stalled || breaks || cutAt || (video.getVideoPlaybackQuality && video.getVideoPlaybackQuality().totalVideoFrames > 0);
    return code === 4 && (ready || described === loaded) && !played;
  }

  /* ── subtitles drawn over the picture ── */

  /* A text subtitle the server leaves out of the picture is drawn here as a track of the video's, in windows of the title's time read as they are asked for. */
  var DRAWS_TEXT = typeof video.addTextTrack === 'function' && typeof window.VTTCue === 'function';
  var CUES_AGAIN_MS = 10000;  // a window that failed is not asked for again before this
  var CUES_WAIT_MS = 90000;   // the server may read a window for a minute
  var lettered = null;        // {key, url, size, track, loaded, asking}
  var cueTracks = {};         // a video keeps every track it is given: one for each subtitle
  var unreadables = {};       // the subtitles the server could not read, started again burned in

  function takeLettered() {
    var id = play.subtitle;
    if (!DRAWS_TEXT || id === null || id === undefined || play.subtitle_burned !== false) { dropLettered(); return; }
    var key = play.rating_key + '/' + id;
    var url = play.url.replace(/index\.m3u8$/, 'subtitles/' + encodeURIComponent(id) + '.vtt');
    // The same subtitle of a new stream has the same cues: only the address is new.
    if (!lettered || lettered.key !== key) {
      dropLettered();
      var sub = {}, list = play.subtitle_tracks || [];
      for (var i = 0; i < list.length; i++) if (String(list[i].id) === String(id)) sub = list[i];
      var track = cueTracks[key] || (cueTracks[key] = video.addTextTrack('subtitles', sub.label || '', sub.language || ''));
      lettered = { key: key, track: track, loaded: {} };
    }
    lettered.url = url;
    lettered.size = play.subtitle_window_s || 0;
    lettered.asking = {};
    lettered.track.mode = 'showing';
    askCues();
  }

  function lettering(of) {
    return [of.subtitle, of.subtitle_burned, of.subtitle_window_s].join('/');
  }

  function dropLettered() {
    if (!lettered) return;
    var track = lettered.track;
    lettered = null;
    while (track.cues && track.cues.length) track.removeCue(track.cues[0]);
    track.mode = 'disabled';
  }

  /* The window where the film is, then the one after it: one at a time, as the server reads few
     at once. */
  function askCues() {
    var mine = lettered;
    if (!mine) return;
    var size = mine.size, end = play && play.duration_s;
    var at = size ? Math.floor(Math.max(0, position()) / size) * size : 0;
    var wanted = size ? [at, at + size] : [0];
    for (var i = 0; i < wanted.length; i++) {
      var from = wanted[i];
      if (mine.loaded[from]) continue;
      if (!mine.asking[from] && (!size || !end || from < end)) askWindow(mine, from);
      return;
    }
  }

  function askWindow(mine, from) {
    var url = mine.url, xhr = new XMLHttpRequest(), over = false;
    mine.asking[from] = url;
    function again(ms) {
      setTimeout(function () {
        if (mine.asking[from] === url) delete mine.asking[from];
        if (lettered === mine) askCues();
      }, ms);
    }
    var late = setTimeout(function () {
      if (over) return;
      over = true;
      xhr.abort();
      again(CUES_AGAIN_MS);
    }, CUES_WAIT_MS);
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || over) return;
      over = true;
      clearTimeout(late);
      if (lettered !== mine || mine.url !== url) return;
      var status = xhr.status;
      if (status === 503 || status === 429) { again((parseFloat(xhr.getResponseHeader('Retry-After')) || 2) * 1000); return; }
      if (status === 422) { unreadable(mine); return; }
      // Refused or gone: asking again changes nothing, so it plays on without them.
      if (status === 404 || status === 410) return;
      if (status !== 200) { again(CUES_AGAIN_MS); return; }
      delete mine.asking[from];
      if (!mine.loaded[from]) {
        var cues = parseCues(xhr.responseText);
        for (var i = 0; i < cues.length; i++) { lift(cues[i]); mine.track.addCue(cues[i]); }
        mine.loaded[from] = true;
      }
      askCues();
    };
    xhr.open('GET', url + (mine.size ? '?from=' + from : ''), true);
    xhr.send();
  }

  /* The server could not read it after all: the same play again, which burns it into the
     picture. Once, should it say so again. */
  function unreadable(mine) {
    var first = !unreadables[mine.key];
    unreadables[mine.key] = true;
    dropLettered();
    if (first && play) ask('again', true);
  }

  function parseCues(text) {
    var out = [], blocks = String(text || '').replace(/\r\n?/g, '\n').split(/\n{2,}/);
    for (var b = 0; b < blocks.length; b++) {
      var lines = blocks[b].split('\n'), at = 0;
      while (at < lines.length && lines[at].indexOf('-->') < 0) at += 1;
      if (at === lines.length) continue;
      var times = lines[at].split('-->');
      var start = stamp(times[0]), end = stamp(times[1]);
      var words = lines.slice(at + 1).join('\n').replace(/\n+$/, '');
      if (!isNaN(start) && !isNaN(end) && words) out.push(new window.VTTCue(start, end, words));
    }
    return out;
  }
  function stamp(text) {
    var parts = String(text).replace(/^\s+/, '').split(/\s+/)[0].split(':'), sum = 0;
    for (var i = 0; i < parts.length; i++) sum = sum * 60 + Number(parts[i]);
    return sum;
  }

  /* Browsers lay cues over the whole video, its bars and all: they are kept over the foot of the
     picture, and above the controls while those show. Hung from their foot where the browser
     can; else, as in Chrome, on a line counted up from the bottom, as they grow upwards. */
  var CUE_GAP = 0.025;       // of the screen's height, under the cues
  var HANGS = Boolean(window.VTTCue) && 'lineAlign' in window.VTTCue.prototype;
  var cueLine = 'auto';      // a percent of the screen's height where cues hang, a line, or the browser's own

  function placeCues() {
    var line = cueEnd();
    if (line === cueLine) return;
    cueLine = line;
    if (!lettered) return;
    var track = lettered.track;
    for (var i = 0; track.cues && i < track.cues.length; i++) lift(track.cues[i]);
    // Chrome moves a cue already on screen only once it is shown again.
    var up = [];
    for (i = 0; track.activeCues && i < track.activeCues.length; i++) up.push(track.activeCues[i]);
    for (i = 0; i < up.length; i++) { track.removeCue(up[i]); track.addCue(up[i]); }
  }

  function cueEnd() {
    var high = window.innerHeight, wide = window.innerWidth;
    if (!high || !wide || !video.videoWidth || !video.videoHeight) return 'auto';
    var picture = video.videoHeight * Math.min(wide / video.videoWidth, high / video.videoHeight);
    var gap = (high - picture) / 2 + Math.max(CUE_GAP * high, picture * 0.04);
    var controls = document.getElementById('bt');
    if (controls && !(hidden && shown === 'play') && !panel) {
      var scale = Math.min(wide / 1920, high / 1080);
      gap = Math.max(gap, (high - 1080 * scale) / 2 + (64 + controls.offsetHeight) * scale + CUE_GAP * high);
    }
    if (HANGS) return Math.round(Math.max(10, 100 - gap / high * 100) * 10) / 10;
    // The height of a line: browsers size cues to a twentieth of the video's height, tv.css spaces them.
    var line = 0.05 * high * 1.3;
    return -1 - Math.ceil(gap / line);
  }

  var CUE_WIDTH = 80;        // percent of the screen's width a cue may take, clear of its edges

  function lift(cue) {
    cue.size = CUE_WIDTH;
    cue.snapToLines = cueLine === 'auto' || !HANGS;
    cue.line = cueLine === 'auto' || HANGS ? cueLine : cueLine - rows(cue.text) + 1;
    if (HANGS) cue.lineAlign = cueLine === 'auto' ? 'start' : 'end';
  }
  /* The lines a cue takes on screen, as near as can be told: Chrome puts its first on the line it is
     given and the rest below, so a cue of more lines is given a higher one. A letter is about half
     as wide as cues are high, a twentieth of the screen. */
  function rows(text) {
    var lines = String(text).replace(/<[^>]*>/g, '').split('\n'), most = window.innerWidth * CUE_WIDTH / 100 / (0.05 * window.innerHeight * 0.5), n = 0;
    for (var i = 0; i < lines.length; i++) n += Math.max(1, Math.ceil(lines[i].length / most));
    return n;
  }

  video.addEventListener('timeupdate', askCues);
  video.addEventListener('seeking', askCues);
  video.addEventListener('loadedmetadata', placeCues);

  /* Whether the browser holds more of the film past where it stands. */
  function ahead() {
    var held = video.buffered, at = video.currentTime;
    if (!held || typeof held.length !== 'number') return false;
    for (var i = 0; i < held.length; i++) if (held.start(i) <= at + 1 && held.end(i) > at + 2) return true;
    return false;
  }
  /* Seconds the browser holds past where it stands. */
  function aheadS() {
    var held = video.buffered, at = video.currentTime, most = 0;
    if (!held || typeof held.length !== 'number') return 0;
    for (var i = 0; i < held.length; i++) if (held.start(i) <= at + 1 && held.end(i) - at > most) most = held.end(i) - at;
    return most;
  }
  /* Whether WebKit has frozen what hls.js plays: a seek made as a film starts (hls.js makes one over
     a gap at its start, and to where it starts) can leave the playhead still, though the video holds
     plenty past it and says it can play, or is seeking there still (video-dev/hls.js#8177). */
  function frozen(at) {
    return !!hls && nudges < 2 && wanted && !video.paused && at - movedAt > STALL_MS &&
      (video.seeking || video.readyState >= 3) && ahead();
  }
  /* Whether the video holds nothing past where it stands: what froze it is what has not come. */
  function starved() {
    var held = video.buffered, at = video.currentTime;
    if (!held || typeof held.length !== 'number') return false;
    for (var i = 0; i < held.length; i++) if (held.start(i) <= at + 1 && held.end(i) > at + 2) return false;
    return true;
  }

  /* Whether the video holds more of what it plays, or stands paused. */
  function holds() { return ready && there && !broken && !reloadDue && !video.error && (!wanted || (!stalled && ahead())); }

  /* mediaman restarted: the video plays on to the end of what it holds. */
  function playOut() {
    onOld = true;
    heldOut = false;
    // It would go on asking for segments that are gone.
    if (hls) hls.stopLoad();
  }

  /* From what the TV held of the stream before a restart to the play's own, over the last picture. */
  function toOwn(at) {
    still();
    quietOf = play.play_id;
    pickUpKey = play.rating_key;
    load(at);
  }

  function unload() {
    heldOut = onOld = false;
    landed();
    loaded = null;
    ready = there = blocked = stalled = broken = reloadDue = mending = false;
    overAt = null;
    aim = null;
    clearTimeout(aimTimer);
    if (hls) { hls.destroy(); hls = null; }
    if (video.getAttribute('src')) {
      try { video.pause(); } catch (e) { /* Nothing played. */ }
      video.removeAttribute('src');
      video.load();
    }
  }

  function load(from) {
    unload();
    loaded = play.play_id;
    place = from || 0;
    puts = 0;
    mends = 0;
    nudges = 0;
    begunThere = false;
    movedAt = loadedAt = now();
    countedAtLoad = counted;
    adaptLoaded();
    if (byHls === null) byHls = !native() && sources();
    if (byHls) loadHls(play.play_id, play.url);
    else {
      video.src = play.url;
      video.load();
      // Given before anything is fetched, it is where the browser starts, not a jump from the start.
      if (place) putThere();
      start();
    }
    takeLettered();
  }

  /* hls.js's own policy but for the wait for a segment's first byte, 10 s of its own: mediaman or Plex may take
     longer, and one dropped and asked for anew starts over. */
  var SEGMENTS = { default: {
    maxTimeToFirstByteMs: 20000, maxLoadTimeMs: 120000,
    timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
    errorRetry: { maxNumRetry: 6, retryDelayMs: 1000, maxRetryDelayMs: 8000 }
  } };
  function loadHls(id, url) {
    if (!window.Hls) {
      hlsWait = function (came) {
        if (loaded !== id) return;
        if (came && window.Hls) loadHls(id, url); else broke(false);
      };
      fetchHls();
      return;
    }
    /* Demuxing in a worker keeps it off the page; the worker is a file of ours, as the CSP allows no
       blob: one. One that fails to start, hls.js drops for demuxing in the page. */
    var worker = body.getAttribute('data-hls-worker');
    // What has played is let go of: a TV has little memory, and a step back stays within this.
    var h = hls = new window.Hls({ enableWorker: !!worker, workerPath: worker || null, startPosition: place, maxBufferLength: 30, backBufferLength: 30, fragLoadPolicy: SEGMENTS });
    h.on(window.Hls.Events.ERROR, function (event, data) {
      if (h !== hls || !data.fatal || onOld) return;
      var media = data.type === window.Hls.ErrorTypes.MEDIA_ERROR;
      // A 4xx, but for a timeout or too many asked at once, is mediaman's own no: asked again, it says no again.
      var code = data.response && data.response.code;
      refusedOf = !media && code >= 400 && code < 500 && code !== 408 && code !== 429 ? id : null;
      if (media && (hevcFailed(function () { if (!copyFailed()) broke(true); }) || copyFailed())) return;
      broke(media);
    });
    h.on(window.Hls.Events.MANIFEST_PARSED, function () { if (h === hls) start(); });
    h.loadSource(url);
    h.attachMedia(video);
  }

  /* hls.js, fetched once: ahead of the first film where the TV plays no HLS itself, once Home has
     settled, or as a film needs it. `hlsWait`: the film waiting for it, told whether it came. */
  var HLS_SOON_MS = 5000;
  var hlsScript = null, hlsWait = null, hlsSoon = null;
  function fetchHls() {
    if (hlsScript || window.Hls) return;
    var script = hlsScript = document.createElement('script');
    script.src = body.getAttribute('data-hls');
    // A page in its place, or a script that does not parse, brings no Hls: a film after may fetch it again.
    script.onload = function () { if (!window.Hls) hlsScript = null; heardHls(true); };
    script.onerror = function () { hlsScript = null; heardHls(false); };
    body.appendChild(script);
  }
  function heardHls(came) {
    var wait = hlsWait;
    hlsWait = null;
    if (wait) wait(came);
  }
  function fetchHlsSoon() {
    if (hlsSoon || native() || !sources()) return;
    hlsSoon = setTimeout(fetchHls, HLS_SOON_MS);
  }

  function atPlace() {
    if (there || !loaded || video.seeking) return;
    // A browser that lands elsewhere each time, as it plays, is left where it lands.
    var off = Math.abs(video.currentTime - place) >= 3;
    if (!off || (puts > 1 && begunThere && wanted && now() - putAt > GIVE_UP_MS)) there = true;
    else if (!puts || (puts < 2 && now() - putAt > PUT_AGAIN_MS)) putThere();
  }
  function putThere() {
    puts += 1;
    putAt = now();
    try { video.currentTime = place; } catch (e) { /* Too early; canplay comes. */ }
  }

  function start() {
    if (wanted) go();
  }

  function go() {
    wanted = true;
    blocked = false;
    stopping = '';
    movedAt = now();
    var mine = loaded;
    if (overAt !== null) return;
    var promise = video.play();
    if (promise && promise.then) {
      promise.then(function () {
        if (mine === loaded) soundNote();
      }, function (e) {
        if (mine !== loaded || !e || e.name !== 'NotAllowedError') return;
        if (video.muted) needsKey(); else silently(mine);
      });
    }
    show();
  }
  /* A browser that starts a film only after a key may start it silent: it plays so, and its sound
     comes back at the next key. Where even that is refused, OK is asked for. */
  function silently(mine) {
    video.muted = hushed = true;
    var again = video.play();
    if (!again || !again.then) { soundNote(); return; }
    again.then(function () { if (mine === loaded) soundNote(); }, function () {
      if (mine !== loaded) return;
      video.muted = hushed = false;
      needsKey();
    });
  }
  var SOUND_NOTE = 'Press any key for sound';
  function soundNote() {
    if (!hushed) return;
    note(SOUND_NOTE, undefined, undefined, glyph('audio'));
    clearTimeout(noteTimer);
  }
  function unhush() {
    if (!hushed) return;
    hushed = false;
    video.muted = false;
    if (noteText === SOUND_NOTE) hideNote();
  }
  function needsKey() {
    blocked = ready = true;
    wanted = false;
    show();
    tell();
  }
  function hold() {
    wanted = false;
    video.pause();
    show();
  }
  function seek(to) {
    var end = video.duration || (play && play.duration_s) || 0;
    if (end) to = Math.min(to, end - 1);
    if (onOld && playRun === boot) { toOwn(Math.max(0, to)); tick(); return; }
    place = Math.max(0, to);
    there = false;
    puts = 0;
    begunThere = false;
    movedAt = now();
    putThere();
    atPlace();
    tick();
  }
  /* A place a person asked for: an intro or credits there are theirs to watch. Into the credits that end an episode,
   the next one is offered, with no countdown. `stepped`: a step of a run, which the bubble adds up. */
  var TIP_MS = 900;          // the bubble stays this long after the last step
  var TIP_HALF = 100;        // half the bubble's width, where the browser cannot say
  var tipping = false, tipTimer = null, run = 0, tipHalf = TIP_HALF;
  function seekAsked(to, stepped) {
    clearTimeout(aimTimer);
    aim = null;
    var from = position() || 0;
    var list = (play && play.markers) || [], last = null, past = false;
    for (var i = 0; i < list.length; i++) {
      if (to >= list[i].start_s && to < list[i].end_s) {
        skipped[list[i].start_s] = true;
        if (endsIt(list[i])) last = list[i];
      }
      // The phone's Skip: from inside a marker to its end.
      if (from >= list[i].start_s && from < list[i].end_s && Math.abs(to - list[i].end_s) < 1) past = true;
    }
    if (past) dip(to);
    // Asked in a skip's fade to black, it is the jump the black was waiting for.
    else if (jumpTimer) jump(to);
    else seek(to);
    if (last && hasNext() && wanted && !upCard) {
      if (entered) leaveMark();
      upCard = { play: play.play_id, until: 0, sought: last };
    }
    if (stepped) strides.sum -= to - place;
    tip(Math.round(stepped ? strides.sum : (past ? to : place) - from));
  }
  /* The bubble over the bar, saying where the film goes and how far: `by`, in seconds. */
  function tip(by) {
    run = by;
    tipping = true;
    clearTimeout(tipTimer);
    tipTimer = setTimeout(function () { tipping = false; hush(); }, TIP_MS);
    bar();
    // The bubble's width, read once its words are in: bar() itself never reads the layout, so that a
    // bar drawn anew is never laid out before it is placed.
    var bubble = document.getElementById('tipb'), wide = bubble && bubble.offsetWidth;
    if (wide && wide / 2 !== tipHalf) { tipHalf = wide / 2; bar(); }
    hush();
  }
  function endsIt(m) {
    var end = video.duration || (play && play.duration_s) || 0;
    return m.kind === 'credits' && (m.final || Boolean(end) && m.end_s >= end - 1);
  }
  function setVolume(level) {
    video.volume = level;
    canVolume = Math.abs(video.volume - level) < 0.02;
  }

  function position() {
    if (overAt !== null) return overAt;
    return there ? video.currentTime : place;
  }

  function stateNow() {
    if (broken) return 'error';
    if (overAt !== null) return 'ended';
    if (!ready) return 'loading';
    if (!wanted) return 'paused';
    return stalled ? 'buffering' : 'playing';
  }

  function report() {
    if (canVolume === null) {
      var was = video.volume;
      setVolume(was === 1 ? 0.99 : 1);
      video.volume = was;
    }
    var out = {
      play_id: play.play_id, state: stateNow(), position_s: position() || 0, played_s: counted,
      volume: video.volume, muted: Boolean(video.muted), can_volume: canVolume,
    };
    if (overAt !== null && ranOut === play.play_id) out.counted = true;
    if (broken && cutOffOf === play.play_id) out.error = begunOf === play.play_id || cutAt ? 'cut_off' : 'not_coming';
    return out;
  }

  /* The stream stopped. Try once more when the server next answers, and say so if that fails. A
     film whose stream stopped coming, with no error of decoding, is started again from its place by
     the server, which says so where it cannot reach Plex. `decoded`: the browser could not decode
     what came. */
  var netBroke = false;      // whether every break counted was of the stream's coming
  var begunOf = null;        // the play whose picture has played
  var begunKey = null;       // and its title
  var waitAsk = null;        // the play asked to start again as it waited, till the server answers
  var waitWhy = '';          // what kept it from starting again, while it tries again by itself
  var cutOffOf = null;       // the play given up on as its stream stopped coming, not for its picture
  var cutAt = 0;             // when Plex stopped sending a film that had played, through its starts again by itself
  var cutSeen = 0;           // when such a film's stream stopped, till a poll sent since says mediaman answers
  var goneOf = null;         // the play whose stream ended on the server once its picture had played, asked for again by itself
  var goneHeard = 0;         // when that ask was answered with a yes
  var heldOut = false;       // a stream that stopped coming, played on to the end of what the TV holds of it
  var onOld = false;         // the video still plays the stream from before mediaman restarted, to the end of what it holds
  var againTimer = null;     // the next start again of a film Plex stopped sending
  var cutTries = 0;          // of those, so far
  var cutAskedAt = 0;        // when the last of them was asked for
  function broke(decoded) {
    // The old stream's end is no break of the play's own: tick() moves on to that.
    if (!loaded || broken || reloadDue || overAt !== null || asked === play.play_id || onOld) return;
    // What it holds yet is played first, while it plays: the break is taken where that runs out.
    if (!decoded && ready && wanted && !stalled && ahead()) { heldOut = true; return; }
    heldOut = false;
    var from = position();
    if (!ready && byHls === false && sources()) byHls = true;
    // Mended in place, it is not a break: the stream is still loaded anew before it is given up on.
    if (decoded && hls && mends < 2) { mend(from); return; }
    netBroke = !decoded && (!breaks || netBroke);
    breaks += 1;
    // Plex's, once a poll sent since then is answered: with mediaman out of reach, it is not.
    if (netBroke && !cutAt && !cutSeen && !away && begunOf === play.play_id) { cutSeen = now(); tell(); }
    // Plex's, each break has it tried again, further apart each time, till the wait is given up on.
    if (netBroke && cutAt) {
      if (againTimer) return;
      var id = play.play_id;
      var tryAgain = function () {
        againTimer = null;
        if (!play || play.play_id !== id || broken || !cutAt || play.state === 'failed') return;
        cutTries += 1;
        cutAskedAt = movedAt = now();
        waitAsk = id;
        ask('again', true);
      };
      place = from;
      var wait = cutTries ? cutAskedAt + Math.min(CUT_GAP_MAX_MS, CUT_GAP_MS * Math.pow(2, cutTries - 1)) - now() : 0;
      if (wait > 0) againTimer = setTimeout(tryAgain, wait);
      else tryAgain();
      return;
    }
    if (breaks > 2 && netBroke && (tries < 2 || waitWhy)) {
      tries += 1;
      place = from;
      movedAt = now();
      waitAsk = play.play_id;
      ask('again', true);
      return;
    }
    if (breaks > 2) {
      broken = true;
      if (netBroke) cutOffOf = play.play_id;
      tell();
      show();
      return;
    }
    reloadSoon(from);
  }
  /* A picture hls.js could not decode is mended where it stands, as hls.js advises: its decoder
     started anew, then again with its audio codec swapped. Attached anew, the video is paused. */
  var mends = 0, mending = false;
  function mend(from) {
    mends += 1;
    place = from;
    there = false;
    puts = 0;
    mending = true;
    hls.config.startPosition = from;
    if (mends > 1) hls.swapAudioCodec();
    hls.recoverMediaError();
  }
  function reloadSoon(from) {
    place = from;
    there = false;
    stalled = true;
    reloadDue = true;
    // Whatever it holds past here is not played on behind the wait's still: it starts again from here.
    try { video.pause(); } catch (e) { /* Nothing plays. */ }
    falteredAt = now();
    show();
  }

  /* A browser may take no place until it plays. */
  function triesAnew() {
    if (!begunThere) puts = 0;
    begunThere = true;
  }
  function begun() {
    pickUpKey = null;
    begunOf = play && play.play_id;
    begunKey = play && play.rating_key;
    // It plays again: no start again is waited for.
    clearTimeout(againTimer);
    againTimer = null;
    retriesOver();
    if (!ready) begunThere = false;
    triesAnew();
    atPlace();
    if (!ready) wake();
    ready = true;
    stalled = blocked = false;
    movedAt = now();
    show();
    if (play && lostChange && lostChange.play === play.play_id) {
      var said = lostChange.said;
      lostChange = null;
      note(said[0], undefined, undefined, said[1] === 'subs' ? subsGlyph() : glyph(said[1]));
    }
    sayConverted();
    sayLoud();
    tell();
  }

  /* An original that did not play here, or that the server failed to start, plays converted: said once for the title.
   One known beforehand to play converted failed at nothing, so is not said. A quality picked by hand needs no word. */
  function sayConverted() {
    if (!play || convertedSaid === play.play_id || play.copied || (play.quality || 'original') !== 'original') return;
    var failed = (fellBackOf[play.rating_key] || play.original_why === 'start_failed') && !fellBackSaid[play.rating_key];
    if (!failed && (!play.original_why || KEPT_WHY[play.original_why])) return;
    convertedSaid = play.play_id;
    if (!failed) return;
    fellBackSaid[play.rating_key] = true;
    var w = video.videoWidth;
    var named = /^\d+p/.exec(play.played_quality || '');
    var of = named ? named[0] : w >= 1900 ? '1080p' : w >= 1260 ? '720p' : w >= 840 ? '480p' : '';
    note('Original didn’t play on this TV. Playing ' + (of || 'a converted copy'), undefined, undefined, glyph('quality'), READ_MS);
  }

  function finish() {
    overAt = (play && play.duration_s) || video.duration || position();
    show();
    tell();
  }

  function readyPaused() {
    if (!loaded || ready || wanted) return;
    ready = true;
    show();
    tell();
  }

  video.addEventListener('loadedmetadata', function () {
    described = loaded;
    describedAt = now();
    // What was put before the length was known may be lost.
    puts = 0;
    atPlace();
    readyPaused();
    if (mending) { mending = false; if (wanted) go(); }
  });
  video.addEventListener('canplay', atPlace);
  video.addEventListener('seeked', atPlace);
  video.addEventListener('playing', function () {
    // It plays from the start for a moment before it is at its place.
    if (loaded && !video.seeking) begun();
  });
  video.addEventListener('pause', function () {
    // A browser pauses a stream that failed: nobody paused the film.
    if (!loaded || !ready || video.ended || video.error || reloadDue || broken || mending || overAt !== null) return;
    wanted = false;
    if (there) keepPlace(video.currentTime);
    show();
    tell();
  });
  video.addEventListener('play', function () {
    if (!loaded || !ready) return;
    wanted = true;
    blocked = false;
    show();
    tell();
  });
  video.addEventListener('ended', function () {
    if (!loaded || !ready) return;
    // A segment that would not play can end the stream early: far from the film's end, that is a break.
    if (play.duration_s && position() < play.duration_s - SHORT_END_S) broke(false);
    else finish();
  });
  video.addEventListener('error', function () {
    if (!hls && !onOld && video.getAttribute('src') && !hevcFailed(function () { if (!(undecodable() && copyFailed())) broke(undecodable()); }) && !(undecodable() && copyFailed())) broke(undecodable());
  });

  function keepPlace(time) {
    keptAt = now();
    remember(KEPT_PLACE, play.play_id + ' ' + Math.floor(time));
  }

  /* An automatic stream's quality follows the connection: tv/adapt.js decides from what tick() sees,
     and mediaman restarts the stream at the step it is told. A hand-picked quality has no `adapt`
     and none of this runs. */
  var adaptOf = null, adaptBase = 0, adaptJumped = false, hevcFrom = 0, hevcTold = null;
  function adapter() { return play && play.adapt && window.TV && window.TV.adapt ? window.TV.adapt : null; }
  function adaptLoaded() {
    var a = window.TV && window.TV.adapt;
    hevcFrom = 0;
    if (!a) return;
    if (adaptOf !== play.play_id) { adaptOf = play.play_id; adaptBase = counted; a.start(play.adapt || null, now()); }
    else a.restarted(now());
  }
  var PROVEN_TRIES = 3, STEP_RETRY_MS = 10000;
  var STEP_QUIET_MS = 120000;  // a step asked this long ago whose play never came is not what the next play is
  /* The play a step was asked of, the run of its adapting (null: it has none) and when, until the play that
     takes its place comes: that one starts without a card, and keeps the last picture. */
  var stepping = null, quietOf = null, stepFlying = null;
  function stepTo(what, to, kbps, refused, tries) {
    var id = play.play_id, a = window.TV && window.TV.adapt, moves = what === 'down' || what === 'up';
    if (what !== 'proven') {
      asked = stepFlying = id;
      stepping = { id: id, run: play.adapt ? play.adapt.run : null, at: now() };
    }
    send('step', token, { play_id: id, what: what, to: to, kbps: kbps }, ASK_MS, function (status, got) {
      // Answered or not, the wait is over; a no leaves the usual ways of mending a stall to take over.
      if (what !== 'proven' && asked === id) asked = null;
      if (stepFlying === id) stepFlying = null;
      if (status === 200) {
        if (moves && a) a.accepted(what);
        return;
      }
      if (stepping && stepping.id === id && what !== 'proven') stepping = null;
      if (!play || play.play_id !== id) return;
      if (what === 'proven') {
        // Only what the TV remembers rests on it: asked again, further apart, while mediaman may answer.
        var n = tries || 0;
        if ((!status || status === 429 || status >= 500) && n < PROVEN_TRIES) {
          setTimeout(function () { if (play && play.play_id === id) stepTo(what, to, kbps, null, n + 1); }, STEP_RETRY_MS * Math.pow(2, n));
        }
        return;
      }
      if (moves && a) a.refused(what, now(), status === 409 && got.error === 'not_adapting');
      if (refused) refused();
    });
  }
  /* An HEVC stream this TV cannot show goes back to H.264, once for the play. */
  function hevcFailed(refused) {
    if (!play || !(play.hevc || (play.adapt && play.adapt.hevc)) || hevcTold === play.play_id) return false;
    hevcTold = play.play_id;
    stepTo('nohevc', play.adapt ? play.adapt.step : play.quality, null, refused);
    return true;
  }
  /* An HEVC play, hand-picked or not, that shows no picture: true once it has been sent back. */
  function hevcTick(at, moving) {
    if (!(play.hevc || (play.adapt && play.adapt.hevc)) || hevcFrom < 0) return false;
    if (video.error) return hevcFailed(function () { if (!(undecodable() && copyFailed())) broke(undecodable()); });
    if (!hevcFrom && ready && wanted && !video.paused && !video.seeking && moving) hevcFrom = at;
    else if (hevcFrom && at - hevcFrom >= HEVC_PICTURE_MS) {
      if (!video.videoWidth || !frames()) return hevcFailed(function () { broke(true); });
      hevcFrom = -1;
    }
    return false;
  }
  function adaptTick(at, time, moving) {
    var a = adapter();
    if (!a || play.play_id !== adaptOf) return;
    // A stream being mended or restarted, or one that errored, is not the connection's to judge.
    if (video.error || mending || reloadDue || broken) return;
    if (jumped && !adaptJumped) a.restarted(at);
    adaptJumped = jumped;
    if (hls) { var bw = hls.bandwidthEstimate; a.speed(bw > 0 ? bw / 1000 : 0); }
    if (asked === play.play_id) return;
    var d = a.tick({
      now: at, played_s: counted - adaptBase, media_s: time, ahead_s: aheadS(),
      stalled_ms: ready && stalled ? at - movedAt : 0,
      seeking: !ready || video.seeking || jumped,
      paused: !wanted || video.paused,
      left_s: (video.duration || play.duration_s || 0) - time,
    });
    if (d) stepTo(d.what, d.to, d.kbps);
  }

  function tick() {
    var at = now(), since = Math.min(2000, Math.max(0, at - lastTick));
    lastTick = at;
    // A film paused once its new stream has come is not one that stopped coming, however long the pause.
    if (cutAt && ready && !wanted && described === loaded && loadedAt > cutAt) cutAt = cutTries = 0;
    // hls.js asks for a segment again for half a minute before it gives up, and each start again
    // by itself has three of those: past this long, the film is said to have stopped coming.
    if (cutAt && play && loaded === play.play_id && !broken && asked !== play.play_id && at - cutAt > CUT_MS) {
      clearTimeout(againTimer);
      againTimer = null;
      broken = true;
      cutOffOf = play.play_id;
      tell();
      show();
    }
    // Until a new run of mediaman has started it again, there is no stream to go on to.
    if (onOld && playRun === boot && wanted && (stalled || !ahead())) toOwn(position());
    if (heldOut && loaded && (stalled || !ahead())) broke(false);
    if (startAt && play && loaded === play.play_id && !ready && !broken && !cutAt && overAt === null && asked !== play.play_id &&
      at - startAt > START_GIVE_UP_MS) startGivenUp();
    if (shown === 'load' && !buttons.length && startAt && at - startAt >= START_SLOW_MS) show();
    if (loaded && overAt === null && !broken && !reloadDue) {
      var time = video.currentTime;
      // As a film plays on, which a seek's jump is not; a browser may not say that it plays.
      var moving = wanted && !video.paused && !video.seeking && time > lastTime && time - lastTime < 2;
      if (moving) { triesAnew(); jumped = false; }
      else if (time !== lastTime) jumped = true;
      // Paused as it lands, it shows where it is.
      if (landing && (moving || !wanted)) landed();
      if (!there && (moving || (ready && wanted))) atPlace();
      if (!wanted && at - movedAt > 5000) readyPaused();
      if (time !== lastTime || (ready && !wanted)) {
        movedAt = at;
        if (ready && wanted && !video.paused) counted += since / 1000;
        if (stalled) { stalled = false; tell(); show(); }
        if (!ready && moving && there) begun();
      } else if (frozen(at)) {
        // A step on, as hls.js steps on a stall of its own, sets it going again.
        nudges += 1;
        movedAt = at;
        video.currentTime = time + hls.config.nudgeOffset;
      } else if (ready && at - movedAt > STALL_MS && !stalled) {
        stalled = true;
        falteredAt = at;
        // With the controller on, a stall with nothing in hand is the connection's, not the copy's.
        if (play.copied && !onOld && !jumped && !(play.adapt && aheadS() < SPEED_AHEAD_S)) {
          if (stallsOf !== play.play_id || counted - stallsAt > STALL_WINDOW_S) { stallsOf = play.play_id; stallsCount = 0; }
          stallsAt = counted;
          if (++stallsCount >= STALLS_TO_CONVERT) copyFailed('stalls');
        }
        tell();
        show();
      }
      // Some browsers stop short of the end and never say so.
      if (stalled && at - movedAt > 5000 && video.duration && time > video.duration - 3) finish();
      // The same stream, loaded anew where it stands, asks for that segment again: once, and not
      // counted as a break.
      // A seek into what Plex has not made yet is let finish.
      else if (ready && wanted && !hls && !onOld && !video.seeking && !starvedAgain && asked !== play.play_id && at - movedAt > STARVED_MS && starved()) {
        starvedAgain = true;
        reloadSoon(position());
      }
      else if (wanted && at - movedAt > BROKEN_MS) {
        // Frozen again once its stream was loaded anew and came, with more of it in hand: Plex
        // answers, and it is the picture that does not play here.
        var suspect = breaks > 0 && describedAt >= loadedAt && !waitWhy && !starved();
        if (!(suspect && copyFailed(true))) broke(suspect);
      }
      else if (play.copied && !onOld && ready && wanted && counted - countedAtLoad >= 2) {
        if (frames()) { copyPlays(); surroundFailed(); }
        else if (at - loadedAt > COPY_WAIT_MS) copyFailed();
      }
      // A minute played since the stream was last loaded anew forgives the breaks before it.
      if (counted - countedAtLoad > 60) { breaks = mends = nudges = 0; starvedAgain = false; }
      if (ready && wanted && there && time - play.start_s > 60) tries = 0;
      // A restart that plays a moment and fails again is the same wait for Plex.
      if (cutAt && counted - countedAtLoad > CUT_OVER_S) { cutAt = cutTries = 0; show(); }
      if (!onOld && !hevcTick(at, moving)) adaptTick(at, time, moving);
      lastTime = time;
      if (there && ready && at - keptAt > STORE_MS) keepPlace(time);
    }
    if (shown === 'slow') show();
    if (pending && mode === 'code') {
      if (now() >= pending.until) codeGone();
      else put('cd', codeLine());
    }
    if (play && play.state === 'upnext' && endsAt && asked !== play.play_id) {
      if (at >= endsAt && at >= autoAt) ask('auto');
      else put('inn', String(nextLeft(endsAt)));
    }
    if (shown === 'credits' && upCard && upCard.until) put('inn', String(nextLeft(upCard.until)));
    if (play) bar();
    if ((stalled || reloadDue) && which() !== shown) show();
    // A seek the browser takes a while over says so at once, over the controls as they are. Only
    // a wait's own page keeps the pill otherwise.
    if (shown !== 'buf') {
      var seekWait = shown === 'play' && video.seeking && at - putAt >= SEEK_WAIT_MS && !landingQuiet();
      tellPill(document.getElementById('nw'), seekWait ? waitWords() : null, seekWait ? 'nw on' : 'nw');
    }
    skipMarks();
    rest();
  }
  setInterval(tick, 500);

  /* ── intros and credits ── */

  var skipped = {};          // of the play, by where each starts: a marker is skipped once
  var noteTimer = null;
  var noteText = '';
  var entered = null;        // {play, m, last, at, land, count}: the marker the TV plays in, where in it the TV began it, and its timing
  var LAND_S = { intro: 3, credits: 4 };
  var COUNT_S = 5;
  var NEXT_S = 10;           // the next episode's countdown, as long as mediaman's own
  var upCard = null;         // {play, until}: the next episode, offered over the last credits; until is 0 where it waits for a press
  var ranOut = null;         // the play whose countdown over its credits ran out

  /* Where its person wants it, the TV plays on past an intro or credits: a remote may have no key to skip with.
   It lands a few seconds in, so nothing is cut off at its first frame. Credits that end the title play on under the next episode's card. */
  function skipMarks() {
    if (entered && (!play || entered.play !== play.play_id || !there || video.seeking)) leaveMark();
    if (upCard && !wanted) dropCard();
    var sought = upCard && upCard.sought, at = video.currentTime;
    if (sought && there && !video.seeking && (at < sought.start_s || at >= sought.end_s)) dropCard();
    if (!play || !play.auto_skip || !loaded || !ready || !there || !wanted || video.seeking || overAt !== null || broken || reloadDue) return;
    var t = video.currentTime, list = play.markers || [];
    var goesOn = !!play.next && play.next.season != null;
    for (var i = 0; i < list.length; i++) {
      var m = list[i];
      if (t < m.start_s || t >= m.end_s - 1 || skipped[m.start_s]) continue;
      var last = endsIt(m);
      if (last && !goesOn) continue;
      var name = m.kind === 'intro' ? 'intro' : 'credits';
      if (!entered || entered.m.start_s !== m.start_s || t < entered.at) entered = timed(m, last, name, t);
      var left = entered.land + entered.count - (t - entered.at);
      if (left > 0) {
        if (left <= entered.count) countNote(name, left);
        return;
      }
      if (last) offerNext();
      else jumpPast(m, name);
      return;
    }
    if (entered) leaveMark();
  }

  /* The jump comes before the marker's last second, where nothing is skipped: a short one counts
     less, and one with no room for a count of 2 is jumped past without one. */
  function timed(m, last, name, t) {
    var room = m.end_s - 1.5 - t, land = LAND_S[name], count = last ? 0 : COUNT_S;
    if (!last && land + count > room) {
      count = Math.floor(room - land);
      if (count < 2) { count = 0; land = Math.max(0, Math.min(land, room)); }
    }
    return { play: play.play_id, m: m, last: last, at: t, land: land, count: count };
  }

  function jumpPast(m, name) {
    entered = null;
    skipped[m.start_s] = true;
    dip(m.end_s);
    note(name === 'intro' ? 'Skipped intro' : 'Skipped credits');
  }

  /* A skip's jump: the picture fades to black and only then jumps, so nothing of where it lands
     shows before the black. It holds black, with no frozen frame and no word of a wait, for
     LAND_QUIET_MS, says a longer wait over the black, and fades back as the film plays on there.
     Under reduced motion it cuts. A wait's own still (tv.css's #fr.on) is left as it is. */
  var landing = 0, jumpTimer = null, dipTimer = null, dipping = null;
  function dip(to) {
    var frame = document.getElementById('fr');
    clearTimeout(jumpTimer);
    jumpTimer = null;
    if (!frame || frame.className === 'on') { seek(to); return; }
    clearTimeout(dipTimer);
    // An old still would show through the black.
    if (frame.getContext) frame.width = frame.width;
    frame.className = 'fr-dark';
    dipping = play.play_id;
    if (calm()) jump(to);
    else jumpTimer = setTimeout(function () { jump(to); }, DARK_MS);
  }
  function jump(to) {
    clearTimeout(jumpTimer);
    jumpTimer = null;
    if (!play || play.play_id !== dipping || loaded !== dipping) { landed(); return; }
    seek(to);
    landing = now();
    tell();
  }
  function landed() {
    landing = 0;
    clearTimeout(jumpTimer);
    jumpTimer = null;
    var frame = document.getElementById('fr');
    if (!frame || frame.className !== 'fr-dark') return;
    frame.className = 'fr-back';
    dipTimer = setTimeout(function () { if (frame.className === 'fr-back') frame.className = ''; }, DIP_MS);
  }
  function landingQuiet() { return Boolean(landing) && now() - landing < LAND_QUIET_MS; }
  function calm() { return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }

  /* The card counts down as mediaman's does at the end. Where it runs out, the episode ends where
     it is: a jump to its end would have the stream fill again, for nothing. */
  function offerNext() {
    if (!upCard) {
      upCard = { play: play.play_id, until: play.autoplay === false || play.missing ? 0 : now() + NEXT_S * 1000 };
      show();
    }
    if (upCard.until && now() >= upCard.until) endEarly();
  }
  function endEarly() {
    upCard = entered = null;
    ranOut = play.play_id;
    finish();
    video.pause();
  }
  function dropCard() {
    upCard = null;
    show();
  }
  function watchCredits() {
    if (entered) skipped[entered.m.start_s] = true;
    entered = null;
    dropCard();
  }

  /* Its number ticks where a reader is not read. OK with the controls hidden keeps it, as Back does. */
  function countNote(name, left) {
    var n = Math.ceil(left);
    var spoken = n + (n === 1 ? ' second' : ' seconds');
    if (!note('Skipping ' + name + ' in <span aria-hidden="true"></span><span class="sr">' + spoken + '. Press OK to watch it.</span><span aria-hidden="true"> s · Press OK to watch it</span><i class="dr"></i>', n, 'Skipping ' + name)) return;
    var bar = document.getElementById('sk').getElementsByTagName('i')[0];
    if (!bar) return;
    bar.style.webkitAnimationDuration = bar.style.animationDuration = entered.count + 's';
    bar.style.webkitAnimationDelay = bar.style.animationDelay = (left - entered.count) + 's';
  }

  function counting() {
    var node = document.getElementById('sk');
    return !!(entered && play && entered.play === play.play_id && node && node.className === 'sk on' && noteText.indexOf('Skipping') === 0);
  }

  function hideNote() {
    var node = document.getElementById('sk');
    clearTimeout(noteTimer);
    noteText = '';
    if (node) node.className = 'sk';
    room();
  }

  function topClass() {
    var node = document.getElementById('sk');
    return node && node.className === 'sk on' ? 'top noted' : 'top';
  }
  function room() {
    var top = document.getElementById('tp');
    if (!top) return;
    if (top.className !== topClass()) top.className = topClass();
    var pill = document.getElementById('nw'), seen = pill && pill.className === 'nw on' ? 'hidden' : '';
    if (top.style.visibility !== seen) top.style.visibility = seen;
  }

  function leaveMark() {
    entered = null;
    if (noteText.indexOf('Skipping') === 0) hideNote();
    if (upCard) dropCard();
  }

  function keepMark() {
    if (!counting()) return false;
    skipped[entered.m.start_s] = true;
    entered = null;
    hideNote();
    return true;
  }

  /* A note is written once, as it comes, so that a reader of the status hears it once. `key` says which note it is;
   `n` ticks in its first span; `mark` is the picture before it; `ms`, how long it stays. */
  function note(text, n, key, mark, ms) {
    var node = document.getElementById('sk');
    if (!node) return false;
    key = key || text;
    var wrote = noteText !== key || node.className !== 'sk on';
    if (wrote) node.innerHTML = (mark || glyph('step')) + text;
    noteText = key;
    if (n !== undefined) node.getElementsByTagName('span')[0].textContent = String(n);
    node.className = 'sk on';
    room();
    clearTimeout(noteTimer);
    noteTimer = setTimeout(function () { node.className = 'sk'; room(); }, ms || SKIPPED_MS);
    return wrote;
  }

  function put(id, text) {
    var node = document.getElementById(id);
    if (node && node.innerHTML !== text) node.innerHTML = text;
  }
  var BAR_W = 1680;          // the bar's width on the stage: tv.css sets it 120 px in from either side
  /* The bar, wherever the controls are drawn. Its fill and knob move by transform, which a TV's
     browser hands to its GPU, so that nothing is laid out again as the film plays. */
  function bar() {
    var fill = document.getElementById('pr');
    if (!fill || !play) return;
    var total = play.duration_s || video.duration || 0, at = (aim !== null ? aim : position()) || 0;
    var f = total ? Math.max(0, Math.min(1, at / total)) : 0, x = BAR_W * f;
    move(fill, 'scaleX(' + f.toFixed(4) + ')');
    move(document.getElementById('bf'), 'scaleX(' + (total ? Math.min(1, loadedTo() / total) : 0).toFixed(4) + ')');
    move(document.getElementById('kn'), 'translateX(' + x.toFixed(1) + 'px)');
    move(document.getElementById('tip'), 'translateX(' + x.toFixed(1) + 'px)');
    put('el', clock(at));
    put('re', total ? '−' + clock(total - at) : '');
    if (tipping) {
      put('tipt', clock(at));
      put('tipd', (run < 0 ? '−' : '+') + (Math.abs(run) >= 60 ? clock(Math.abs(run)) : Math.abs(run) + ' s'));
      // The bubble keeps whole inside the bar at either end, its pointer still on the knob.
      var bubble = document.getElementById('tipb'), tail = document.getElementById('tipa');
      var shift = Math.max(tipHalf, Math.min(BAR_W - tipHalf, x)) - x;
      if (bubble) bubble.style.marginLeft = shift.toFixed(1) + 'px';
      if (tail) tail.style.marginLeft = (-10 - shift).toFixed(1) + 'px';
    }
  }
  function move(node, how) {
    if (node) node.style.webkitTransform = node.style.transform = how;
  }
  function loadedTo() {
    var held = video.buffered, at = video.currentTime;
    try {
      for (var i = 0; held && i < held.length; i++) {
        if (held.start(i) <= at + 1 && at <= held.end(i)) return held.end(i);
      }
    } catch (e) { /* A browser that cannot say has nothing shown. */ }
    return 0;
  }

  /* ── pages ── */

  var WHY = {
    tv: 'The TV couldn’t open the picture. Your place is kept.<br>Try again, or watch it on your phone or computer.',
    gone: 'It stopped on the server. Your place is kept.<br>Try again, or watch it on your phone or computer.',
    silent: 'mediaman didn’t answer.<br>Try again in a moment.',
    unreachable: 'mediaman couldn’t reach Plex. Your place is kept.<br>Try again in a moment.',
    cut_off: 'mediaman couldn’t get the rest of it from Plex. Your place is kept.<br>Try again in a moment.',
    not_coming: 'mediaman couldn’t get it from Plex. Your place is kept.<br>Try again in a moment.',
    refused: 'mediaman couldn’t do that just now.<br>Try again in a moment.',
    no_next: 'There is no next episode.',
    not_playing: 'This isn’t playing on the TV any more.<br>Start it again on your phone or computer.',
    not_found: 'Plex doesn’t have this one any more.<br>Choose something else.',
    too_many_streams: 'You’re watching on three screens, the most at once.<br>Stop one, then try again.',
    track_unavailable: 'Plex can’t play the audio or subtitles chosen. Your place is kept.<br>Play it with your usual audio and subtitles instead?',
    rate_limited: 'Too many were started in a short time.<br>Wait a minute, then try again.',
    not_set_up: 'mediaman isn’t connected to Plex.<br>Ask an admin to check Settings.',
    superseded: 'Something else was started meanwhile.<br>Try again.',
    another_title: 'The file here is not this title.',
    // The words of a phone (watch/another-copy.js).
    unplayable: 'Plex can’t play this file.<br>Choose something else.',
    // Said where nobody is chosen on the TV, which cannot ask for another copy.
    unplayable_dolby_vision_5: 'Its Dolby Vision picture can’t play on this TV, and Plex can’t convert it.<br>' +
      'Choose ‘Get another copy’ on your phone or laptop to swap in one that plays.',
  };
  var RETRYING = {
    unreachable: 'mediaman couldn’t reach Plex. Your place is kept.<br>Trying again by itself.',
    not_coming: 'mediaman couldn’t get it from Plex. Your place is kept.<br>Trying again by itself.'
  };
  var FOR_GOOD = { another_title: 1, unplayable: 1, unplayable_dolby_vision_5: 1 };

  /* ── another copy of a file that cannot play, asked for here as on a phone ──
     The words are those of the card on a phone (watch/another-copy.js), which this page cannot load. */

  var COPY_PATH = 'app/another-copy/';
  var COPY_POLL_MS = 3000;
  var COPY_DOWNLOAD_POLL_MS = 30000;  // a download takes minutes to hours: nobody waits on it by the second
  var COPY_STEPS = ['Looking for a copy that plays', 'Downloading it', 'Replacing the old copy'];
  var COPY_WAITS = 'Waiting for space';  // while the copy found is not fetched yet
  var COPY_UNDER_WAY = { looking: 0, downloading: 1, replacing: 2 };
  var COPY_LEAVE = 'You can leave this page &mdash; the copy keeps coming.';
  var COPY_OFFER = 'Get another copy fetches a different copy of this title. It takes a few minutes.';
  var COPY_OFFER_DOLBY = 'Get another copy replaces it with a copy without Dolby Vision that plays here. It takes a few minutes.';
  var COPY_SAYS_OLD_FILE = /old copy is still there/;
  var COPY_FAILED = 'Couldn’t start it. Nothing changed. Try again in a moment.';
  var COPY_NOT_EITHER = 'The new copy didn&rsquo;t play here either.';
  var COPY_NOT_PLAYED = 'The original didn’t play here, and neither did a converted copy.';
  /* What each end says: its title, line, note and, for Dolby Vision, its line; `says`, the server's own words, replace the line and the note. */
  var COPY_ENDS = {
    waiting: ['No other copy yet', 'No copy that plays here is available yet. Nothing was removed.', 'mediaman checks again daily and swaps it in when one appears.', '', 'No copy without Dolby Vision is available yet. Nothing was removed.'],
    retry: ['Couldn’t finish getting a copy', 'mediaman found a copy but couldn’t finish. The file you have is untouched.', 'mediaman tries again daily.', 'says'],
    not_in_arr: ['This can’t be swapped', 'mediaman has nowhere to get another copy of this title from. Nothing changed.', '', 'says'],
    // A step this page does not know, from a mediaman of another version.
    unknown: ['Another copy was asked for', 'See how it’s going on your phone or laptop.'],
  };
  /* {play, key, data, error, asked, lost, timer, heard, old, tried, presses, posting}: the swap of the play's
     title as the server has it: data is its last answer, null while none was asked for. The server
     keeps a swap as done for ever, so a done that is the first answer is the copy that did not play
     (old), offered again. */
  var copy = null;
  function copyOffered() {
    // The TV failing to open a converted stream that took an original's place is no better than an unplayable file.
    var left = play.error === 'tv' && ((!play.copied && fellBackOf[play.rating_key]) || convertedSaid === play.play_id || Boolean(play.original_why && !KEPT_WHY[play.original_why]));
    return (/^unplayable/.test(play.error || '') || left) && Boolean(play.rating_key && me && me.viewer && window.TV && window.TV.api);
  }
  function copyStop() {
    if (copy && copy.timer) clearTimeout(copy.timer);
    copy = null;
  }
  function copyNow() {
    if (copy && copy.play !== play.play_id) copyStop();
    if (!copy) {
      copy = { play: play.play_id, key: play.rating_key, answered: false, data: null, error: null, asked: false, lost: false, timer: null, polling: false, heard: false, old: false, tried: false, oldAtPress: false, presses: 0, posting: false };
      copyPoll(copy);
    }
    return copy;
  }
  function copyEnded(data) {
    return data && (data.step === 'done' || Boolean(COPY_ENDS[data.step]));
  }
  /* *quiet*: the answer was asked for before a press, or while one is on its way, and may not know of it. */
  function copyTake(c, data, quiet) {
    var was = c.data && c.data.step;
    var waited = Boolean(c.data && c.data.waits);
    var wasOld = c.old;
    if (!c.heard) { c.heard = true; c.old = data.step === 'done'; }
    else if (data.step && data.step !== 'done') c.old = false;
    if (data.step === 'done' && (c.old || quiet && c.oldAtPress)) data = { step: null };
    else if (data.step && !copyEnded(data) && COPY_UNDER_WAY[data.step] === undefined) data = { step: 'unknown' };
    if (data.step === null || data.step === undefined) {
      // One asked for before, as with a download a person stopped, is tried again.
      c.tried = Boolean(data.tried);
      c.gaveUp = data.gave_up ? data.reason : '';
      // Nothing under way, though a press went unanswered: it never arrived.
      if (c.lost) { c.lost = false; c.asked = false; c.data = null; c.error = COPY_FAILED; }
      // Nothing under way after all: the offer is the way on, not a step left standing.
      else if (!c.asked || !quiet) { c.asked = false; c.data = null; }
      return (was !== undefined && was !== null) || c.old !== wasOld;
    }
    c.asked = true;
    c.lost = false;
    c.error = null;
    c.data = data;
    return was !== data.step || waited !== Boolean(data.waits);
  }
  function copyPoll(c) {
    c.timer = null;
    if (c.polling || copy !== c || !play || play.play_id !== c.play) return;
    c.polling = true;
    var early = c.presses, sent = c.posting;
    window.TV.api.get(COPY_PATH + encodeURIComponent(c.key), function (status, got) {
      c.polling = false;
      if (copy !== c || copyEnded(c.data)) return;
      var changed = status === 200 && got && copyTake(c, got, sent || early !== c.presses || c.posting);
      var first = !c.answered;
      c.answered = true;
      if (changed || first) show();
      copySchedule(c);
    });
  }
  // Nothing is under way while the offer shows: the press is what starts it. A page nobody sees asks nothing.
  function copySchedule(c) {
    if (copy !== c || c.timer || c.polling || document.hidden || !c.asked || copyEnded(c.data)) return;
    var slow = c.data && c.data.step === 'downloading';
    c.timer = setTimeout(function () { copyPoll(c); }, slow ? COPY_DOWNLOAD_POLL_MS : COPY_POLL_MS);
  }
  document.addEventListener('visibilitychange', function () {
    if (!copy) return;
    if (copy.timer) { clearTimeout(copy.timer); copy.timer = null; }
    if (document.hidden || copy.polling) return;
    if (copy.asked && !copyEnded(copy.data)) copyPoll(copy);
  });
  function copyPress() {
    var c = copyNow();
    if (c.asked) return;
    c.asked = true;
    c.lost = false;
    c.error = null;
    c.data = { step: 'looking' };
    c.presses++;
    c.oldAtPress = c.old;
    c.posting = true;
    focus = 0;
    window.TV.api.post(COPY_PATH + encodeURIComponent(c.key), {}, function (status, got) {
      c.posting = false;
      if (copy !== c) return;
      c.heard = true;
      if (status === 200 && got && got.step) copyTake(c, got);
      else if (status >= 400 && status < 500) { c.asked = false; c.data = null; c.error = COPY_FAILED; }
      // No answer, or the server's trouble: the swap may be under way, and the server says so.
      else c.lost = true;
      show();
    });
    if (c.timer) clearTimeout(c.timer);
    copyPoll(c);
    show();
  }
  function copySteps(at, all, waits) {
    var out = '<div class="cst">';
    for (var i = 0; i < COPY_STEPS.length; i++) {
      var mode = all || i < at ? 'done' : i === at ? 'now' : 'next';
      out += '<div class="cs ' + mode + '"><span class="ci">' + (mode === 'done' ? glyph('tick') : '') + '</span>' + (waits && mode === 'now' ? COPY_WAITS : COPY_STEPS[i]) + (mode === 'now' ? '<i class="cb"></i>' : '') + '</div>';
    }
    return out + '</div>';
  }
  /* The failed play's page while its title can be swapped for a copy that plays; null where it
     cannot be, as with nobody chosen on the TV. */
  function copyPage() {
    if (!copyOffered()) return null;
    var c = copyNow(), data = c.data, step = data && data.step;
    if (COPY_UNDER_WAY[step] !== undefined) {
      return page(middle('Getting another copy', copySteps(COPY_UNDER_WAY[step], false, data.waits) + '<div class="cn">' + COPY_LEAVE + '</div>', [['Back', 's']]));
    }
    if (step === 'done') {
      return page(middle('Another copy is ready', copySteps(0, true) + '<div class="cn">' + (data.reason ? esc(data.reason) : 'The new copy is in. It plays here now.') + '</div>', [['Play', 'r'], ['Back', 's']]));
    }
    var end = COPY_ENDS[step];
    if (end) {
      var told = end[3] && data.reason ? esc(data.reason) : '';
      var line = end[4] && play.error === 'unplayable_dolby_vision_5' ? end[4] : end[1];
      // The server says the old copy is there only where it can see its file: say the rest here.
      var kept = told && step === 'retry' && !COPY_SAYS_OLD_FILE.test(data.reason) ? '<div class="cn">Nothing was removed.</div>' : '';
      return page(middle(end[0], told ? told + kept : line + (end[2] ? '<div class="cn">' + end[2] + '</div>' : ''), [['Back', 's']]));
    }
    if (!c.answered && !c.asked) return page(middle('One moment', 'Checking this title.', [['Back', 's']], SPIN));
    var why = c.gaveUp ? esc(c.gaveUp) : c.old ? COPY_NOT_EITHER : play.error === 'tv' ? COPY_NOT_PLAYED : play.error === 'unplayable_dolby_vision_5' ? 'Its Dolby Vision picture can’t play on this TV, and Plex can’t convert it.' : 'Plex can’t play this file.';
    return page(middle('This file can&rsquo;t play here', why + '<div class="cn">' + (play.error === 'unplayable_dolby_vision_5' ? COPY_OFFER_DOLBY : COPY_OFFER) + (c.error ? '<br>' + c.error : '') + '</div>',
      [[c.tried ? 'Try again' : 'Get another copy', 'g'], ['Back', 's']]));
  }
  var ICONS = {
    play: 'M7 4l13 8-13 8z', pause: 'M6 4h4v16H6zM14 4h4v16h-4z',
    tick: 'M9 16.2L4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z', step: 'M4 4v16l12-8zM17 4h3v16h-3z', stop: 'M5 5h14v14H5z',
    eps: 'M3 5h4v4H3zM9 6h12v2H9zM3 10h4v4H3zM9 11h12v2H9zM3 15h4v4H3zM9 16h12v2H9z',
    audio: 'M5 9h4l5-5v16l-5-5H5zM16.5 8.2l1.4-1.4a7.3 7.3 0 010 10.4l-1.4-1.4a5.3 5.3 0 000-7.6z',
    quality: 'M3 6h18v2H3zM3 11h18v2H3zM3 16h18v2H3zM14 4h3v6h-3zM6 9h3v6H6zM12 14h3v6h-3z',
  };
  function glyph(name, kind) { return '<svg class="i' + (kind ? ' ' + kind : '') + '" viewBox="0 0 24 24"><path d="' + ICONS[name] + '"/></svg>'; }
  // A frame with lines in it: its hole is cut by the rule, not drawn.
  var SUBS = 'M2 5h20v14H2zM4 7v10h16V7zM6 13h5v2H6zM12.5 13H18v2h-5.5zM6 10h8v2H6zM15.5 10H18v2h-2.5z';
  function subsGlyph() { return '<svg class="i" viewBox="0 0 24 24"><path fill-rule="evenodd" d="' + SUBS + '"/></svg>'; }
  function tenGlyph(on) {
    return '<svg class="i i10" viewBox="0 0 24 24"><g' + (on ? '' : ' transform="matrix(-1 0 0 1 24 0)"') + '>' +
      '<path d="M17 6.6A7.5 7.5 0 1 1 12 4.5" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 1.5v6l4-3z"/></g>' +
      '<text x="12" y="15.4" text-anchor="middle">10</text></svg>';
  }

  var BRAND = document.querySelector('.brand').outerHTML;
  var BOOT = document.querySelector('.mid').outerHTML;
  var SPIN = '<div class="spin"><i></i></div>';
  var buttons = [];          // what the page offers: [label, action]

  function offer(list, apart) {
    buttons = list;
    var out = '<div class="bs">';
    for (var i = 0; i < list.length; i++) {
      if (i === apart) out += '<span class="sp"></span>';
      out += '<button type="button" class="b" id="b' + i + '">' + list[i][0] + '</button>';
    }
    return list.length ? out + '</div>' : '';
  }
  function middle(head, lines, list, extra) {
    return '<div class="mid">' + BRAND + (extra || '') + '<div class="h">' + head + '</div><div class="l">' + lines + '</div>' + offer(list) + '</div>';
  }
  function starter() { return play ? play.by : null; }
  /* Everyone whose play it is: its person, then whoever watches it with them. */
  function watching() { return play && play.by ? [play.by].concat(play.together || []) : []; }
  var WATCHING_FACES = 4;    // of them, drawn in a row, each over the edge of the one before
  var WHO_GONE_MS = 200;     // that their line takes to go, as tv.css fades it
  /* Their faces and their names, as one: two are both named, more are counted. */
  function together(after) {
    var all = watching();
    // The count stays with its word where the line breaks.
    var names = all.length < 3 ? all.join(' and ') : all[0] + ' and ' + (all.length - 1) + '\u00a0others';
    return all.slice(0, WATCHING_FACES).map(function (w) { return face(w, true); }).join('') + esc(names) + (after || '');
  }
  /* Who watches it, in a line of its own on the page that loads it and under its title: written
     again by itself as someone says they watch it too, so that the page it stands on (the spinner,
     the controls and their focus) is not drawn again. */
  function who(name) {
    var node = document.getElementById('wh');
    if (!node) return;
    var several = watching().length > 1;
    var said = name === 'load' ? together(several ? ' are starting it' : ' is starting it') : several ? together() : '';
    if (node.mmSaid === said) return;
    // Told while its page is up, it comes in by itself; drawn with its page, it comes with it.
    var news = node.mmSaid !== undefined && !calm();
    clearTimeout(node.mmGone);
    node.className = node.className.replace(' is-new', '').replace(' is-gone', '');
    // The last of its company gone while its page is up, it goes as it came: its words stay till it has.
    if (news && !said) {
      node.mmSaid = said;
      node.className += ' is-gone';
      node.mmGone = setTimeout(function () {
        node.innerHTML = '';
        node.className = node.className.replace(' is-gone', '');
      }, WHO_GONE_MS);
      return;
    }
    node.mmSaid = node.innerHTML = said;
    watchFaces();
    if (news) { void node.offsetWidth; node.className += ' is-new'; }
  }
  function everyone() { return (me.people && me.people.length ? me.people : [me.owner]); }
  /* A person's picture over their letter, which shows where there is none or it fails to load.
     The letter is drawn from an attribute, so the words of the page stay the person's name. */
  function face(name, small) {
    var url = me && me.avatars && me.avatars[name];
    return '<span class="av' + (small ? ' av--s' : '') + '" data-l="' + esc(initials(name)) + '">' +
      (url ? '<img src="' + esc(url) + '" alt="">' : '') + '</span>';
  }
  var FACES_MAX = 7;         // in a row on the TV, the last of them standing for any more
  function faces() {
    var all = everyone();
    var listed = all.length > FACES_MAX ? all.slice(0, FACES_MAX - 1) : all;
    return '<div class="ppl">' + listed.map(function (w) {
      // A long name breaks after a dot or a dash before it breaks inside a word.
      return '<div class="pp">' + face(w) + '<div class="pn">' + esc(w).replace(/([._-])/g, '$1<wbr>') + '</div></div>';
    }).join('') + (listed.length < all.length ? '<div class="pp"><span class="av" data-l="+' + (all.length - listed.length) + '"></span></div>' : '') + '</div>';
  }
  function gone() { this.className = 'gone'; }
  function watchFaces() {
    var pictures = stage.getElementsByTagName('img');
    for (var i = 0; i < pictures.length; i++) pictures[i].onerror = gone;
  }
  function leave() { return token ? [['Back', 'i']] : []; }
  function page(inner) { return '<div class="page">' + inner + '</div>'; }
  /* The picture, and over it the shade the words need: one layer, so that it fades in whole and
     the picture is never less shaded than it ends. */
  function art(shaded) {
    return '<div class="pic" id="pic">' + (shaded ? '<div class="shade"></div>' : '') + '</div>';
  }
  function titles() {
    return '<div class="t1">' + esc(play.title) + '</div><div class="t2">' + under(play) + '</div>';
  }
  function codeLine() {
    var left = clock((pending.until - now()) / 1000);
    if (pending.match) return 'This number works for ' + left + '.';
    if (pending.ranOut === 'wrong') return 'The number typed was wrong. This is a new code. It works for ' + left + '.';
    if (pending.ranOut === 'stopped') return 'Pairing was stopped. This is a new code. It works for ' + left + '.';
    return pending.ranOut ? 'The last code ran out. This one works for ' + left + '.' : 'This code works for ' + left + '.';
  }
  /* Minutes while there are more than one, then seconds by fives: the page is drawn anew only as
     the words change. */
  function waitLeft() {
    var s = Math.max(0, Math.ceil((waitUntil - now()) / 1000));
    if (s > 60) return Math.ceil(s / 60) + ' minutes';
    return Math.max(5, Math.ceil(s / 5) * 5) + ' seconds';
  }
  function nextLeft(until) { return Math.max(0, Math.ceil((until - now()) / 1000)); }
  /* As the skip's count is: drawn once, so that a reader says it once; only its number ticks. */
  var upLine = { of: '', html: '' };
  function nextLine(until, of) {
    if (askNote) return 'Next episode couldn’t start';
    if (!until) return play.missing ? esc(play.missing) : 'Next episode';
    of = play.play_id + ' ' + of;
    if (upLine.of !== of) {
      var n = nextLeft(until);
      upLine = { of: of, html: '<span aria-hidden="true">Next episode in <span id="inn">' + n + '</span> s</span>' +
        '<span class="sr">Next episode in ' + n + (n === 1 ? ' second' : ' seconds') + '.</span>', left: n };
    }
    return upLine.html;
  }
  function playNow(until) {
    return [(until && !askNote ? '<span class="cd" aria-hidden="true"><i id="ndr"></i></span>' : '') + 'Play now', 'k'];
  }
  function marks() {
    var total = play.duration_s, at = [], left = [], i;
    for (i = 0; i < (play.markers || []).length; i++) at.push(play.markers[i].start_s, play.markers[i].end_s);
    for (i = 0; i < (play.chapters || []).length; i++) at.push(play.chapters[i].start_s);
    for (i = 0; total && i < at.length; i++) {
      if (at[i] > 0 && at[i] < total) left.push((at[i] / total * 100).toFixed(2) + '%');
    }
    return left;
  }
  function markNodes() {
    var out = '';
    for (var i = 0, n = marks().length; i < n; i++) out += '<i id="m' + i + '"></i>';
    return out;
  }
  /* What would be a style in the markup, which browsers from before style-src-attr refuse. */
  function dress() {
    var picture = document.getElementById('pic');
    if (picture) {
      var wide = window.TV && window.TV.api && window.TV.api.width ? window.TV.api.width() : 0;
      var art = play.art_url + (wide > 0 ? (play.art_url.indexOf('?') < 0 ? '?w=' : '&w=') + wide : '');
      var url = 'url("' + encodeURI(art) + '")';
      if (dressed !== url) picture.style.backgroundImage = dressed = url;
    }
    if (shown !== 'play' && shown !== 'pause') return;
    var left = marks();
    for (var i = 0; i < left.length; i++) {
      var node = document.getElementById('m' + i);
      if (node) node.style.left = left[i];
    }
  }
  /* No box: shade from the top and the bottom edge, so the film shows through in the middle and
     the words sit on dark. The "Paused" chip stands over the bar, which it never moves; the bubble
     over the knob says where a seek goes. */
  function overlay(paused) {
    return '<div class="ov" id="ov"><div class="sc-p"></div><div class="sc-t"></div><div class="sc-b"></div>' +
      '<div class="top" id="tp">' + titles() + '<div class="who wg" id="wh"></div></div><div class="bot" id="bt">' +
      (paused ? '<div class="pz" id="pz"><div>' + (stopping ? glyph('stop') + stopping : blocked ? glyph('play') + 'Press OK to play' : glyph('pause') + 'Paused' + (play && play.paused_by && me && me.people && me.people.length > 1 ? '<span class="by"> by ' + face(play.paused_by, true) + esc(play.paused_by) + '</span>' : '')) + '</div></div>' : '') +
      '<div class="ln"><div class="bar" id="sb"><div class="rl"><b class="bf" id="bf"></b><b class="p" id="pr"></b>' + markNodes() + '</div>' +
      '<div class="kn" id="kn"><b></b></div><div class="tip" id="tip" aria-hidden="true"><div id="tipb"><b id="tipt"></b><span id="tipd"></span><i id="tipa"></i></div></div></div>' +
      '<div class="tms"><span id="el"></span><span id="re"></span></div></div>' +
      controls(paused) + '</div></div>';
  }
  /* Play and the steps of 10 s at the left; what else there is at the right. */
  function controls(paused) {
    var list = [[tenGlyph(false) + '<span class="sr">Back 10 seconds</span>', 'b'],
      [glyph('pause', 'i-pause') + glyph('play', 'i-play') +
        '<span class="sr">' + (paused ? 'Play' : 'Pause') + '</span>', 'p'],
      [tenGlyph(true) + '<span class="sr">Forward 10 seconds</span>', 'f']];
    if (tracksOffered()) list.push([subsGlyph() + 'Audio &amp; subtitles', 't']);
    if (hasNext()) list.push([glyph('step') + 'Next episode', 'k']);
    if (episodesOffered()) list.push([glyph('eps') + 'Episodes', 'e']);
    list.push([glyph('stop') + 'Stop', 's']);
    return offer(list, 3);
  }
  function hasNext() { return Boolean(play && play.next) && play.next.season !== null && play.next.season !== undefined; }

  /* ── Back to the app: the screen the film was started from, or Home ── */

  var fromApp = false;       // whether the app was on screen as what plays began
  var fromTitle = false;     // and on the title screen it was played from
  var goingBack = null;      // {title}: a film stopped by Back or Episodes, the app to show once it has gone

  function app() { return window.TV && window.TV.screen && window.TV.enter ? window.TV : null; }
  function inApp() { return Boolean(root) && (' ' + root.className + ' ').indexOf(' is-app ') >= 0; }
  function cameFrom(next) {
    fromApp = inApp();
    fromTitle = fromApp && next.via === 'tv' && Boolean(app()) && app().screen.top() === 'title';
  }
  function episodesOffered() {
    return play.season !== null && play.season !== undefined && Boolean(app()) && (fromTitle || Boolean(play.show_ref));
  }
  function backToApp(episodes) {
    goingBack = { title: episodes && !fromTitle ? { ref: play.show_ref, title: play.title } : null };
    ask('stop');
  }
  function backInApp() {
    var to = goingBack, a = app();
    goingBack = null;
    if (!to || !a) return;
    try {
      if (!fromApp) {
        var opened = a.screen.top() !== null;
        a.enter();
        if (opened) a.screen.root('home');
      }
      if (to.title) a.screen.push('title', to.title);
    } catch (e) { /* The app's own screen stays. */ }
  }

  /* ── Audio & subtitles: a panel of the app's (tv/tracks.js), over the film ── */

  var panel = null;          // while it is open: {id, kept, key(action), has(node), close(), busy()}
  var PANEL_KEYS = { 37: 'left', 38: 'up', 39: 'right', 40: 'down', 13: 'ok', 32: 'ok' };
  var BACK_TWICE_MS = 1000;  // a browser's popstate this soon after a Back key is that key again
  var backAt = -Infinity;
  var BACK_HELD_MS = 120;    // a remote repeats a held key faster than this, whether or not the browser marks the repeats

  function tracksOffered() {
    try { return Boolean(window.TV && window.TV.tracks && window.TV.tracks.can(play, me && me.viewer)); } catch (e) { return false; }
  }
  function openTracks() {
    if (panel || !tracksOffered()) return;
    try {
      panel = window.TV.tracks.open(play, me.viewer, function () { panel = null; wake(); });
    } catch (e) { panel = null; }
    hush();
  }
  /* The panel stays over the film it is for, and as the picture starts again with a change it
     sent: Plex may refuse the change, and the panel says so once what played goes on. */
  var RESTARTING = { play: 1, pause: 1, load: 1, soon: 1, buf: 1 };
  function panelStays(name) {
    if (!play) return false;
    if (play.play_id === panel.id) { panel.kept = false; return Boolean(RESTARTING[name]); }
    return Boolean(panel.kept || panel.busy()) && (Boolean(RESTARTING[name]) || name === 'err');
  }
  function toPanel(fn) {
    try { fn(panel); } catch (e) { panel = null; wake(); }
  }

  function codeHead() { return token && me ? 'Pair another person' : 'Watch on this TV'; }

  var PAGES = {
    boot: function () { return page(BOOT) + offer([]); },
    code: function () {
      if (!pending) return PAGES.boot();
      var address = base.replace(/^https?:\/\//, '') + '/pair';
      var picture = qrPicture(base + '/pair#' + pending.code);
      return page('<div class="code"><div class="lc">' + BRAND + '<div class="h">' + codeHead() + '</div>' +
        '<div class="n"><u>1</u><div>On your phone or computer, go to<div class="addr' + (address.length > 30 ? ' addr--long' : '') + '">' + esc(address).replace(/([.\/])/g, '$1<wbr>') + '</div></div></div>' +
        '<div class="n"><u>2</u><div>Type this code<div class="big">' + esc(pending.code.substr(0, 3) + ' ' + pending.code.substr(3)) + '</div></div></div>' +
        '<div class="sm" id="cd"></div>' + offer([['New code', 'n']].concat(leave())) + '</div>' +
        '<div class="rc">' + (picture && picture + '<div class="cap">Or point your phone&rsquo;s camera here.<br>Check the code matches.</div>') + '</div></div>');
    },
    match: function () {
      return page('<div class="mid match">' + BRAND + '<div class="h">Type this number</div>' +
        '<div class="l">Your phone or computer asks for it.</div>' +
        '<div class="big">' + esc(pending.match) + '</div>' +
        '<div class="sm" id="cd"></div>' + offer([['New code', 'n']].concat(leave())) + '</div>');
    },
    press: function () { return page(middle(codeHead(), 'The last code ran out.<br>Press OK for another.', [['New code', 'n']].concat(leave()))); },
    slow: function () { return page(middle('Too many codes', 'A new one comes by itself in ' + waitLeft() + '.', leave(), SPIN)); },
    conn: function () {
      var all = everyone().map(esc);
      var head = all.length > 2 ? 'You can all play here' : all.length > 1 ? all[0] + ' and ' + all[1] + ' can play here' : 'Connected to ' + all[0];
      // Someone paired from the app has pressed the TV's keys already, which lets films start with sound.
      var sound = pairingInApp ? '' : '<br>Press OK on the TV&rsquo;s remote once, so films can start with sound.';
      return page('<div class="hello">' + middle(head, (all.length > 1 ? 'Each of you can start, pause and stop what plays on ' + esc(me.name) + '.' : 'This TV is now called ' + esc(me.name) + '.') + sound,
        [['OK', 'i']], faces()) + '</div>');
    },
    idle: function () {
      return page('<div class="idle">' + middle(esc(me.name) + ' is ready', 'On your phone or computer, open a film,<br>press the TV button and choose ' + esc(me.name) + '.',
        [['Pair another person', 'n'], ['Unpair this TV', 'u']], faces()) + '</div>');
    },
    unpair: function () {
      var all = everyone().map(esc);
      var who = all.length > 1 ? all.slice(0, -1).join(', ') + ' and ' + all[all.length - 1] + ' won&rsquo;t be able to play here<br>until it is paired again.'
        : all[0] + ' won&rsquo;t be able to play here<br>until they pair it again.';
      return page(middle('Unpair this TV?', who, [['Keep it', 'i'], ['Unpair', 'o']]));
    },
    out: function () {
      return page(middle('This TV was unpaired', 'Nothing of yours is left on it.<br>Pair it again to watch.', [['Pair this TV', 'n']]));
    },
    taken: function () { return page(middle('Someone else has this TV now', 'The film stopped. Its place is kept.', [], SPIN)); },
    resuming: function () {
      return page(resumingFrom ? middle('mediaman restarted', 'Picking up ' + esc(endedWith.title) + ' where you were.', [], SPIN)
        : middle('Picking up ' + esc(endedWith.title) + ' where you were.', '', [], SPIN));
    },
    restarted: function () {
      var over = /^(ended|upnext|still)$/.test(endedWith.state);
      return page(middle('mediaman restarted', over ? 'The TV is ready for something else.' : 'Your place in ' + esc(endedWith.title) + ' is kept.', [['OK', 'i']]));
    },
    lost: function () {
      return page(middle(awayHead('Waiting for mediaman'), awayWords(), [], SPIN));
    },
    old: function () {
      return page(middle('This TV&rsquo;s browser can&rsquo;t play films', 'It is missing what mediaman needs.<br>Ask an admin to add this TV by its address.', [['Try anyway', 'a']]));
    },
    load: function () {
      var slow = startAt && now() - startAt >= START_SLOW_MS;
      return art(true) + '<div class="mid start">' + SPIN + titles() + (starter() ? '<div class="sm who" id="wh"></div>' : '') + '</div>' +
        (slow ? '<div class="slow"><div class="t2">Taking longer than usual</div>' + offer([['Stop', 's']]) + '</div>' : offer([]));
    },
    // A step's restart: the film's last picture, held, and nothing on it.
    step: function () { return '<div class="hold"></div>'; },
    soon: function () { return art(true) + '<div class="mid start">' + SPIN + '<div class="l">Starting</div></div>' + offer([]); },
    play: function () { return overlay(false); },
    pause: function () { return overlay(true); },
    /* Over the film's own picture, which stays: the words are in the pill at first, and this
       darkens the picture and takes its middle only once the wait has gone on. */
    buf: function () {
      var words = waitWords();
      return '<div class="wl' + (waitLong ? ' on' : '') + '" id="wl"' + (waitLong ? '' : ' aria-hidden="true"') + '><div class="mid">' + SPIN + '<div class="l">' + words[0] + '</div>' +
        (words[1] && '<div class="t2">' + words[1] + '</div>') + offer(mayLetGo() ? [['Stop', 'x']] : []) + '</div></div>';
    },
    next: function () {
      var after = play.next || {};
      // Cancel comes first and has the focus: whoever wants the next episode need only wait.
      return art() + '<div class="up"><div class="t2" id="in">' + nextLine(endsAt, play.state) + '</div><div class="t1">' + (episode(after, after.title) || esc(play.title)) + '</div>' +
        (askNote && '<div class="t2">' + askNote + '</div>') + offer([['Cancel', 'c'], playNow(endsAt)]) + '</div>';
    },
    credits: function () {
      var after = play.next || {};
      return '<div class="up"><div class="t2" id="in">' + nextLine(upCard.until, 'credits') + '</div><div class="t1">' + episode(after, after.title) + '</div>' +
        (askNote && '<div class="t2">' + askNote + '</div>') + offer([['Watch credits', 'w'], playNow(upCard.until)]) + '</div>';
    },
    still: function () {
      var minutes = Math.max(1, Math.ceil((play.still_in_s || 0) / 60));
      return art(true) + '<div class="stl">' + middle('Are you still watching?', 'Press OK here, or answer on your phone.<br>It stops in ' + minutes + (minutes === 1 ? ' minute' : ' minutes') + ' and keeps your place.' + (askNote && '<br>' + askNote),
        [[glyph('play') + 'Continue watching', 'k'], [glyph('stop') + 'Stop', 's']]).replace(BRAND, '') + '</div>';
    },
    ended: function () {
      return art(true) + '<div class="mid end">' + titles() + '<div class="sm">' + (askNote || (play.missing ? esc(play.missing) : 'That&rsquo;s the end.')) + '</div>' + offer([['Play again', 'r'], ['Close', 's']]) + '</div>';
    },
    err: function () {
      var asking = copyPage();
      if (asking) return asking;
      // Asked again, Plex would refuse the same tracks: the server plays the usual ones.
      var again = play.error === 'track_unavailable' ? 'Play with my usual tracks' : 'Try again';
      var acts = FOR_GOOD[play.error] ? [['Back', 's']] : [[again, 'r'], ['Back', 's']];
      var why = WHY[play.error], title = STOPPED[play.error] || (play.error === 'unreachable' ? plexTitle() : 'This can&rsquo;t play here');
      return page(middle(title, retrying() ? RETRYING[play.error] : askNote || why || WHY.tv, acts));
    },
  };
  var FOCUS = { play: 1, pause: 1 };
  var STOPPED = { cut_off: 'This stopped coming', not_coming: 'This didn&rsquo;t start', another_title: 'Wrong file' };
  /* Plex out of reach: a wait while the TV tries again by itself, then as the film went. */
  function plexTitle() {
    if (retrying()) return 'Waiting for Plex';
    return begunKey === play.rating_key ? STOPPED.cut_off : STOPPED.not_coming;
  }

  function faltering() { return now() - falteredAt >= NET_GRACE_MS; }

  function which() {
    if (play && token && mode !== 'taken') {
      var state = play.state, gone = goneOf === play.play_id;
      if (away && shown !== 'buf' && !pickingUp && !(loaded && ready && !broken && overAt === null)) return 'lost';
      // A step asked for leaves the page as it is: nothing says it is being taken.
      if (asked === play.play_id && stepFlying !== play.play_id) return shown === 'buf' || gone ? 'buf' : 'soon';
      if (state === 'failed') return gone ? 'buf' : 'err';
      if (state === 'upnext') return 'next';
      if (state === 'still' || state === 'ended') return state;
      if (broken || overAt !== null) return 'soon';
      var lost = (breaks && netBroke && begunOf === play.play_id) || cutAt;
      if (!loaded || !ready) return (reloadDue && faltering()) || pickingUp || shown === 'buf' || lost ? 'buf' : quietOf === play.play_id ? 'step' : 'load';
      if (!wanted) return 'pause';
      // The wait for Plex holds its page till the film has played a while: no flip with the controls.
      if (cutAt) return 'buf';
      if (stalled && (faltering() || shown === 'buf') && !landingQuiet()) return 'buf';
      return upCard && upCard.play === play.play_id ? 'credits' : 'play';
    }
    if (mode === 'resuming' && pickingUp) return 'buf';
    var bare = mode === 'boot' || (mode === 'idle' || mode === 'conn' || mode === 'unpair') && !me;
    // What stands stays till it is said; a page with nothing yet has only its wait to tell of.
    if (away && mode !== 'old' && (bare || window.MM.reach.lost())) return 'lost';
    if (mode === 'code' && pending && pending.match) return 'match';
    return bare ? 'boot' : mode;
  }

  var leftTimer = null;
  var shown = '', drawn = '', dressed = '', focus = 0, hideTimer = null, hidden = false;
  var ctlUp = false, ctlOutTimer = null;   // whether the controls are up, and the wait while they go
  // The app opens over the idle page only once the page has loaded; a poll answered before then
  // would have the idle page seen for a frame first.
  var parsed = Boolean(document.readyState && document.readyState !== 'loading'), idleHeld = false;
  if (!parsed) document.addEventListener('DOMContentLoaded', function () {
    parsed = true;
    if (idleHeld) { idleHeld = false; show(); }
  }, false);

  /* A film's start, timed from the page that says so: through a wait or a start again, till it plays. */
  var startKey = null, startAt = 0;
  function timeStart(name) {
    if (name === 'load' || name === 'step') {
      if (startKey !== play.rating_key) { startKey = play.rating_key; startAt = now(); }
    } else if (name !== 'buf' && name !== 'soon') {
      startKey = null;
      startAt = 0;
    }
  }
  /* A start that never plays: an original is tried converted, else it is said not to have started. */
  function startGivenUp() {
    startAt = now();
    if (copyFailed(true)) return;
    // Playback goes on after a restart, however long Plex takes: its start is asked for again.
    if (play.rating_key === pickUpKey) { ask('again', true); return; }
    broken = true;
    if (!breaks || netBroke) cutOffOf = play.play_id;
    tell();
    show();
  }

  function show() {
    var name = which(), from = shown;
    timeStart(name);
    if (name === 'play' || name === 'pause') quietOf = null;
    if (name === 'idle' && !parsed && app()) { idleHeld = true; return; }
    if (panel && !panelStays(name)) toPanel(function (p) { p.close(); });
    var heldAction = buttons[focus] && buttons[focus][1];
    var html = PAGES[name]();
    if (html !== drawn) {
      var kept = name === shown ? focus : (name === 'next' && !endsAt) || (name === 'credits' && !upCard.until) ? 1 : FOCUS[name] || 0;
      if (FOCUS[name] && FOCUS[shown]) {
        kept = focus;
        // A button come or gone beside it (Next episode, as the server learns of one) leaves the
        // ring on the same action, so that OK does what was in focus.
        for (var b = 0; b < buttons.length; b++) if (buttons[b][1] === heldAction) kept = b;
      }
      var before = document.getElementById('ov');
      var was = before ? before.className : '';
      var pausedLine = name === 'play' && shown === 'pause' && document.getElementById('pz');
      swap(name !== shown && !(FOCUS[name] && FOCUS[shown]));
      stage.innerHTML = html;
      who(name);
      // Controls drawn again, as a film pauses or plays on, start from how they were (the overlay's
      // state, the bar and the focus, all set before anything is laid out), so that they move into
      // how they are now rather than cut: they come back in, and Play turns into Pause.
      var after = was && document.getElementById('ov');
      if (after) after.className = was;
      if (pausedLine) fadeOut(pausedLine);
      room();
      watchFaces();
      drawn = html;
      dressed = '';
      focus = Math.min(kept, Math.max(0, buttons.length - 1));
      if (after) bar();
      paint();
      if (after) void after.offsetWidth;
      if (name === 'next' || name === 'credits') drain();
    }
    who(name);
    waiting(name);
    corner();
    if (name !== shown) {
      shown = name;
      pageUp(name !== 'idle');
      if (play) keepEntry();
      hook('mode', name);
      if (name === 'idle') { backInApp(); fetchHlsSoon(); }
      rouse();
      if (name === 'play' && (from === 'buf' || from === 'step')) { clearTimeout(hideTimer); hidden = true; }
      else if (name === 'play' || name === 'pause') wake();
    }
    if (pending) put('cd', codeLine());
    if (play) {
      var until = name === 'credits' ? upCard.until : endsAt;
      if (until) put('inn', String(nextLeft(until)));
      bar();
      dress();
    }
    hush();
  }

  /* A wait grows only as it lasts. A falter of a moment shows nothing; then a pill in the corner
     says so over the film's own picture; only a long wait darkens the picture. As the film comes
     back, the pill fades away without a word. */
  var waitFrom = 0, waitLong = false, waitTimer = null, pillSaid = '';
  function waitWords() {
    var said = away && window.MM.reach.lost();
    if (pickingUp && !said) return resumingFrom ? ['mediaman restarted', 'Picking up ' + esc(endedWith.title) + ' where you were.'] : ['Picking up ' + esc(endedWith.title) + ' where you were.', ''];
    if (waitWhy && !said) return [waitWhy, 'Your place is kept. Trying again by itself.'];
    if (cutAt && !said) return ['Plex stopped sending the picture', 'Your place is kept. Trying again by itself.'];
    return [awayHead('Waiting for the picture'), away ? awayWords() : ''];
  }
  /* `waits`: what is said while core/reach.js does not yet say that mediaman is lost. */
  function awayHead(waits) { return away && window.MM.reach.lost() ? 'Can’t reach mediaman' : waits; }
  /* Whose network is at fault is not known, unless the browser itself says it is offline. */
  function awayWords() {
    if (window.navigator && window.navigator.onLine === false) return 'This TV is offline. Trying again by itself.';
    var lasting = window.MM.reach.lost() && now() - missedSince >= LASTING_MS;
    return 'Trying again by itself.' + (lasting ? '<br>If this lasts, check that this TV is online.' : '');
  }
  function mayLetGo() { return waitLong && Boolean(play); }
  function waiting(name) {
    var pill = document.getElementById('nw');
    var frame = document.getElementById('fr');
    clearTimeout(waitTimer);
    if (name === 'step') return;
    if (shown === 'step' && name !== 'buf' && frame && frame.className === 'on') frame.className = '';
    if (name === 'buf') {
      // A restart that plays shows its film, live and undimmed, under the pill: no still, no Stop.
      // The long wait's page, with its Stop, is held through a start again that plays a moment.
      if (cutAt && ready && !stalled && !(waitLong && counted - countedAtLoad < LONG_HOLD_S && !holdOver)) {
        holdOver = false;
        if (frame && frame.className === 'on') frame.className = '';
        if (waitLong) {
          waitLong = false;
          stage.innerHTML = drawn = PAGES.buf();
          focus = 0;
          paint();
        }
        tellPill(pill, waitWords(), 'nw on');
        return;
      }
      if (shown !== 'buf') {
        waitFrom = now();
        // A skip's black is held: a still would be of what it jumped from.
        if (!frame || (frame.className !== 'on' && frame.className !== 'fr-dark')) still();
      }
      var left = waitFrom + WAIT_LONG_MS - now();
      if (left > 0) waitTimer = setTimeout(show, left);
      else if (!waitLong) {
        waitLong = true;
        stage.innerHTML = drawn = PAGES.buf();
        var layer = document.getElementById('wl');
        if (layer) { layer.className = 'wl'; void layer.offsetWidth; layer.className = 'wl on'; }
        focus = 0;
        paint();
      }
      tellPill(pill, waitWords(), waitLong ? 'nw' : 'nw on');
      return;
    }
    if (shown !== 'buf') return;
    waitLong = false;
    if (frame && frame.className === 'on') frame.className = '';
    pickingUp = false;
    tellPill(pill, null, 'nw');
  }
  function tellPill(pill, words, look) {
    if (!pill) return;
    var said = words ? '<b class="ec"><i></i></b><span class="nwt"><span>' + words[0] + '</span>' + (words[1] && '<span class="nws">' + words[1] + '</span>') + '</span>' : pillSaid;
    // Drawn again only as its words change, so that a reader says them once.
    if (said !== pillSaid) pill.innerHTML = pillSaid = said;
    if (look === 'nw on') pillGone = Infinity;
    else if (pill.className === 'nw on') pillGone = now() + (calm() ? 0 : PILL_OUT_MS);
    if (pill.className === look) return;
    pill.className = look;
    room();
  }
  /* The wait's pill stands in the corner of the controls' title: the title shows only once the
     pill has gone. */
  var pillGone = 0;          // when the pill is off the screen, Infinity while it shows
  var cornerTimer = null;
  function corner() {
    clearTimeout(cornerTimer);
    cornerTimer = null;
    var top = document.getElementById('tp');
    if (!top) return;
    var clear = now() >= pillGone;
    // Gone at once, as a title drawn anew would otherwise fade from where the pill is; back with a fade.
    top.style.transition = clear && !calm() ? 'opacity .25s cubic-bezier(.2, .8, .2, 1)' : 'none';
    top.style.opacity = clear ? '' : '0';
    if (!clear && pillGone !== Infinity) cornerTimer = setTimeout(corner, pillGone - now());
  }
  function still() {
    var frame = document.getElementById('fr');
    var w = video.videoWidth, h = video.videoHeight;
    if (!frame || !frame.getContext || !w || !h) return;
    var k = Math.min(window.innerWidth / w, window.innerHeight / h);
    frame.width = window.innerWidth;
    frame.height = window.innerHeight;
    try {
      frame.getContext('2d').drawImage(video, (frame.width - w * k) / 2, (frame.height - h * k) / 2, w * k, h * k);
      frame.className = 'on';
    } catch (e) { /* The video's own picture is left. */ }
  }

  /* The "Paused" line of a film that plays on stays a moment where it was, and fades. The controls
     under it keep their place: the bar they sit in is held to the bottom. */
  function fadeOut(line) {
    var bot = document.getElementById('bt');
    if (!bot) return;
    line.removeAttribute('id');
    line.className = 'pz gone';
    bot.insertBefore(line, bot.firstChild);
    setTimeout(function () { if (line.parentNode) line.parentNode.removeChild(line); }, LEAVE_MS);
  }

  function drain() {
    var node = document.getElementById('ndr');
    if (node) node.style.webkitAnimationDuration = node.style.animationDuration = upLine.left + 's';
  }

  /* The app's screens leave the page once the app has faded out over this page's screen (tv-app.css). */
  var APP_FADE_MS = 150, pageTimer = null;
  function pageUp(on) {
    clearTimeout(pageTimer);
    if (on) pageTimer = setTimeout(function () { rootClass('tv-page', true); }, APP_FADE_MS);
    else rootClass('tv-page', false);
  }

  /* A class on the page's root, on or off. tv-page: one of this page's own screens is up, rather
     than the idle one the app covers: the app's screens are taken out of the page meanwhile, so
     that a weak TV draws only the film. */
  function rootClass(name, on) {
    if (!root) return;
    var classes = (' ' + (root.className || '') + ' ').replace(' ' + name + ' ', ' ').replace(/^\s+|\s+$/g, '');
    var want = on ? (classes ? classes + ' ' : '') + name : classes;
    if (root.className !== want) root.className = want;
  }

  function swap(moves) {
    if (!moves || !shown) { if (!leftTimer) stage.className = ''; return; }
    clearTimeout(leftTimer);
    leaving.innerHTML = '';
    stage.className = 'in';
    // The idle page the app covered is not seen: it would show through the fade as the app goes.
    if (shown === 'idle' && inApp()) return;
    while (stage.firstChild) leaving.appendChild(stage.firstChild);
    var nodes = leaving.getElementsByTagName('*');
    for (var i = 0; i < nodes.length; i++) nodes[i].removeAttribute('id');
    leftTimer = setTimeout(function () { leftTimer = null; leaving.innerHTML = ''; }, LEAVE_MS);
  }

  function paint() {
    for (var i = 0; i < buttons.length; i++) {
      var node = document.getElementById('b' + i);
      if (!node) continue;
      node.className = i === focus ? 'b f' : 'b';
      // For what reads the page aloud.
      if (i === focus) node.focus();
    }
  }

  function wake() {
    hidden = false;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(function () {
      if (panel) { wake(); return; }
      hidden = true;
      hush();
    }, OVERLAY_MS);
    hush();
  }
  function hush() {
    var node = document.getElementById('ov');
    // The panel is over the controls: they go while it is open, so that none shows through it.
    if (node) node.className = (hidden && shown === 'play' ? 'ov hide' : 'ov') + (shown === 'pause' ? ' paused' : '') + (tipping ? ' seeking' : '') + (panel ? ' tk-on' : '');
    // A toast over the player sits above its controls while they show (tv.css).
    var up = Boolean(node) && !(hidden && shown === 'play') && !panel;
    rootClass('tv-ctl', up);
    // News of the film that their line told comes once they have gone, not through them as they go.
    if (up || ctlUp) {
      clearTimeout(ctlOutTimer);
      rootClass('tv-ctl-out', !up);
      if (!up) ctlOutTimer = setTimeout(function () { rootClass('tv-ctl-out', false); }, CTL_OUT_MS);
    }
    ctlUp = up;
    placeCues();
  }

  var BRIGHT = { play: 1, buf: 1, load: 1, step: 1, soon: 1, next: 1, credits: 1, still: 1, resuming: 1 };
  // Where a press meant for the light would start a film, ask for a code, unpair or leave the page.
  var LIGHT_FIRST = { idle: 1, code: 1, match: 1, unpair: 1, ended: 1, err: 1, out: 1, press: 1, old: 1, conn: 1 };
  var stirredAt = now();
  var litUntil = 0;          // a click until then belongs to the pointer's move that woke the page
  var litByDown = false;

  /* A page nobody does anything at dims, and its words move a little: a bright still picture marks some screens. */
  function rest() {
    var over = now() - stirredAt - (shown === 'pause' ? PAUSED_DIM_MS : IDLE_DIM_MS);
    var look = over < 0 || BRIGHT[shown] ? '' : 'dim d' + Math.floor(over / MOVE_MS) % 4;
    if (body.className !== look) body.className = look;
  }
  function rouse() {
    var dimmed = body.className !== '';
    stirredAt = now();
    rest();
    return dimmed;
  }

  /* ── full screen ── */

  // The first press of any kind asks, unseen, for the whole page full screen: a poll is not a press,
  // and a TV that hides its browser's bars itself loses nothing. Older browsers name it otherwise.
  var root = document.documentElement;
  var askFull = root && (root.requestFullscreen || root.webkitRequestFullscreen || root.webkitRequestFullScreen ||
    root.mozRequestFullScreen || root.msRequestFullscreen);
  var canFull = Boolean(askFull) && document.fullscreenEnabled !== false && document.webkitFullscreenEnabled !== false;
  var fullAsked = false;     // since the page last left full screen
  var RETRY_MS = 60000;
  var retryAt = Infinity;    // when a refused request may be made again

  function isFull() {
    return Boolean(document.fullscreenElement || document.webkitFullscreenElement || document.webkitCurrentFullScreenElement ||
      document.webkitIsFullScreen || document.mozFullScreenElement || document.msFullscreenElement);
  }
  function goFull() {
    if (!canFull || isFull() || (fullAsked && now() < retryAt)) return;
    fullAsked = true;
    retryAt = Infinity;
    try {
      var asking = askFull.call(root);
      if (asking && asking.then) asking.then(null, refusedFull);
    } catch (e) { refusedFull(); }
  }
  function refusedFull() { retryAt = now() + RETRY_MS; }
  /* A browser keeps Escape to leave full screen and gives the page no key for it: with no Back just
     before or after, leaving was the Back, and is said as one. A film only shows its controls for it:
     a leave of the browser's own, with no key at all, never stops it. */
  var LEFT_BACK_MS = 150;
  var keyBackAt = -Infinity;  // the last Back pressed, the app's own too
  function fullChanged() {
    if (isFull()) return;
    fullAsked = false;
    if (document.hidden) return;
    var left = now();
    setTimeout(function () {
      var at = document.activeElement;
      if (document.hidden || keyBackAt >= left - LEFT_BACK_MS || (at && /^(INPUT|TEXTAREA)$/.test(at.tagName || ''))) return;
      if (play && /^(play|pause|buf|load|credits)$/.test(shown)) {
        if (panel) toPanel(function (p) { p.key('back'); });
        else wake();
        return;
      }
      try {
        var back = new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true, cancelable: true });
        if (back.keyCode !== 27) Object.defineProperty(back, 'keyCode', { value: 27 });
        document.dispatchEvent(back);
      } catch (e) { /* A browser without constructed keys leaves it at leaving full screen. */ }
    }, LEFT_BACK_MS);
  }
  ['fullscreenchange', 'webkitfullscreenchange', 'mozfullscreenchange', 'MSFullscreenChange'].forEach(function (name) {
    document.addEventListener(name, fullChanged);
  });
  ['fullscreenerror', 'webkitfullscreenerror', 'mozfullscreenerror', 'MSFullscreenError'].forEach(function (name) {
    document.addEventListener(name, refusedFull);
  });

  /* ── keys ── */

  function act(what, flat) {
    if (what === 'n') {
      if (shown === 'idle') pairingInApp = inApp();
      codes = 0;
      mode = 'code';
      // A number on show ends with its code, at once: nobody is left to type it.
      if (shown === 'match' && pending) { send('code/drop', pending.token, {}, 15000, function () {}); pending = null; }
      newCode(false);
    }
    else if (what === 'a') { begin(); }
    else if (what === 'i') {
      // A code left behind would still pair whoever typed it for its five minutes.
      if (token && pending) { send('code/drop', pending.token, {}, 15000, function () {}); pending = null; }
      mode = token ? 'idle' : mode;
    }
    else if (what === 'u') mode = 'unpair';
    else if (what === 'o') {
      var old = token;
      signedOut();
      loop += 1;
      pairings += 1;
      pending = null;
      send('unpair', old, {}, 15000, function (status) {
        // Where that was not heard, it is told again: this TV would stay paired on the server.
        if (status !== 200) setTimeout(function () { send('unpair', old, {}, 15000, function () {}); }, 5000);
      });
    }
    else if (what === 'k') { if (upCard) upCard.until = 0; ask('next'); }
    else if (what === 'w') watchCredits();
    else if (what === 'c') ask('cancel');
    // Tried again by hand, a film Plex stopped sending has its wait for Plex begin anew.
    else if (what === 'r') { tries = cutTries = 0; if (cutAt) cutAt = now(); ask('again'); }
    else if (what === 's') ask('stop');
    else if (what === 'e') { if (!stopping) backToApp(true); }
    // With the film moving again under the long wait's page, its Stop shows the film rather than stop it.
    else if (what === 'x') { if (cutAt && ready && !stalled) { holdOver = true; show(); } else if (mayLetGo()) letItGo(); }
    else if (what === 'p') { if (wanted) hold(); else go(); tell(); }
    else if (what === 'b' || what === 'f') step(what, flat);
    else if (what === 't') openTracks();
    else if (what === 'g') { if (copyOffered()) copyPress(); }
    show();
  }

  /* A step back or on, held or pressed again and again, goes further: 10 s, 30 s from the fourth step, 60 s from the eighth;
   `flat`, an arrow's, is 10 s. `sum`: the run's steps so far. */
  var STRIDE_MS = 700;       // a step this soon after the last, the same way, is the same run
  var strides = { what: '', n: 0, at: -Infinity, sum: 0 };
  var ARROW_STEP_MS = 250;
  var arrowedAt = -Infinity; // of the last step an arrow took
  /* A run's first step seeks at once. The steps after it move only the place shown, and the run
     seeks there once, AIM_MS after its last step: a key held down fetches the film once, not at each repeat. */
  var AIM_MS = 500;
  var aim = null, aimTimer = null;   // the place a run of steps goes to, till it seeks there
  function step(what, flat) {
    var by = (what === 'b' ? -1 : 1) * stride(what, flat);
    if (strides.n === 1 && aim === null) { seekAsked(position() + by, true); return; }
    var from = aim !== null ? aim : position();
    var end = video.duration || (play && play.duration_s) || 0;
    var to = Math.max(0, end ? Math.min(from + by, end - 1) : from + by);
    strides.sum -= from + by - to;
    aim = to;
    clearTimeout(aimTimer);
    aimTimer = setTimeout(function () {
      var at = aim;
      if (at !== null) seekAsked(at, true);
    }, AIM_MS);
    tip(Math.round(strides.sum));
  }
  function stride(what, flat) {
    var at = now(), n = strides.what === what && at - strides.at < STRIDE_MS ? strides.n + 1 : 1;
    var step = flat ? 10 : n >= 8 ? 60 : n >= 4 ? 30 : 10;
    strides = { what: what, n: n, at: at, sum: (n === 1 ? 0 : strides.sum) + (what === 'b' ? -step : step) };
    return step;
  }

  var keyAt = -Infinity;     // of the last key or click this page was given
  function pressed() {
    active = true;
    keyAt = now();
    if (retryTimer || retries) {
      retriesOver(true);
      if (shown === 'err') show();
    }
    if (codes > 1) codes = 1;
    return lights();
  }
  function lights() { return rouse() && Boolean(LIGHT_FIRST[shown]); }
  function pointed() {
    if (lights()) litUntil = now() + LIT_MS;
  }

  function back() {
    if (play && stopping && !stopSent && /^(play|pause|load|step|soon)$/.test(shown)) { if (app()) backToApp(false); else ask('stop'); return true; }
    if (shown === 'play' && keepMark()) return true;
    if (shown === 'play' && !hidden) { hidden = true; hush(); return true; }
    if ((shown === 'play' || shown === 'pause') && app()) { if (!stopping) backToApp(false); return true; }
    if (shown === 'play') { wake(); return true; }
    if (shown === 'still') { act('k'); return true; }
    if (shown === 'unpair' || (token && (shown === 'code' || shown === 'match' || shown === 'press' || shown === 'slow'))) { act('i'); return true; }
    if (shown === 'next') { act('c'); return true; }
    if (shown === 'credits') { act('w'); return true; }
    if (shown === 'err' || shown === 'ended') { act('s'); return true; }
    if (shown === 'buf' && mayLetGo()) { act('x'); return true; }
    if (shown === 'load' || shown === 'step' || shown === 'soon') { if (!stopping) { if (app()) backToApp(false); else ask('stop'); } return true; }
    return shown === 'pause' || shown === 'buf' || shown === 'still';
  }

  var MEDIA = { 415: 'play', 19: 'pause', 10252: 'both', 179: 'both', 413: 'stop', 178: 'stop', 412: 'b', 417: 'f',
    227: 'b', 228: 'f', 10233: 'next', 176: 'next' };
  // A key a remote sends with no code of its own, known by its name where the app's files read it.
  var NAMED = { play: 415, pause: 19, playpause: 10252, stop: 413, rewind: 412, forward: 417, next: 10233,
    back: 10009, ok: 13, left: 37, up: 38, right: 39, down: 40 };

  function isBackKey(key) { return key === 10009 || key === 461 || key === 27 || key === 8; }
  function codeOf(e) {
    var key = e.keyCode;
    if (key && key !== 229) return key;
    try { return NAMED[window.TV && window.TV.keyOf ? window.TV.keyOf(e) : ''] || key; } catch (x) { return key; }
  }

  /* A Pause holds the countdown: the next episode then waits for Play or OK. */
  function holdCount() {
    heldCount = play.play_id;
    endsAt = 0;
    ask('hold');
    focus = 1;
    paint();
  }
  /* Play or Pause for a film still on its way, which it takes as it comes. */
  function playWhenHere(key) {
    // Gone on from, what comes is another play; else it is this one.
    var another = shown === 'soon' && asked === play.play_id || goneOf === play.play_id;
    var on = key === 'play' || (key === 'both' && (another ? pauseNext : !wanted));
    if (another) pauseNext = !on;
    else if (!loaded) wanted = on;
    else if (on) go();
    else {
      hold();
      // Its length known already, it is ready, paused.
      if (described === loaded) readyPaused();
    }
  }

  function media(key) {
    var toggles = key === 'play' || key === 'pause' || key === 'both';
    if (shown === 'next' && endsAt && (key === 'pause' || key === 'both')) { holdCount(); return; }
    if ((shown === 'next' || shown === 'still') && (key === 'play' || key === 'both')) { act('k'); return; }
    if (play && key === 'stop' && (/^(load|step|soon|next|still|ended)$/.test(shown) || (shown === 'buf' && !ready))) { act('s'); return; }
    if (play && toggles && (shown === 'load' || shown === 'step' || shown === 'soon' || (shown === 'buf' && !ready))) { playWhenHere(key); return; }
    if (!play || !loaded || !ready || (shown !== 'play' && shown !== 'pause' && shown !== 'buf' && shown !== 'credits')) return;
    if (key === 'stop') act('s');
    else if (key === 'b' || key === 'f') act(key);
    else if (key === 'next') { if (hasNext()) act('k'); }
    else if (key === 'both' || (key === 'play') !== wanted) act('p');
    wake();
  }

  document.onkeydown = function (e) {
    unhush();
    var key = codeOf(e);
    var isBack = isBackKey(key);
    pressedKey(e, key, isBack);
    // After the press has done its work: a browser that wants a key before it plays plays first.
    if (!isBack && !e.repeat) goFull();
  };
  function pressedKey(e, key, isBack) {
    if (isBack) {
      // Back held down is one Back: its repeats, marked so or too soon after it to be another press, do nothing.
      var again = e.repeat || now() - backAt < BACK_HELD_MS;
      backAt = now();
      if (again) { e.preventDefault(); return; }
    }
    var used = true, light = pressed();
    if (light && (key === 13 || key === 32)) { e.preventDefault(); return; }
    if (panel && !MEDIA[key]) {
      var said = isBack ? 'back' : PANEL_KEYS[key];
      if (said && !(said === 'ok' && e.repeat)) toPanel(function (p) { p.key(said); });
      e.preventDefault();
      return;
    }
    if (shown === 'restarted') act('i');
    else if (MEDIA[key]) media(MEDIA[key]);
    else if (isBack) used = back();
    else if (key === 13 && shown === 'play' && hidden && keepMark()) used = true;
    // With the controls away the arrows step back and on, as remotes with no keys for it need, until
    // they are let go a moment; held, they step a few times a second.
    else if ((key === 37 || key === 39) && shown === 'play' && (hidden || now() - arrowedAt < STRIDE_MS)) {
      if (now() - arrowedAt >= ARROW_STEP_MS) {
        arrowedAt = now();
        act(key === 37 ? 'b' : 'f', true);
      }
      wake();
    }
    else if (shown === 'play' && hidden && (key === 9 || (key >= 13 && key <= 40))) wake();
    else if (key === 37 || key === 39) {
      if (buttons.length) focus = Math.max(0, Math.min(buttons.length - 1, focus + (key === 39 ? 1 : -1)));
      paint();
      if (shown === 'play') wake();
    } else if (key === 13 || key === 32) {
      if (shown === 'play') wake();
      if (buttons[focus] && (!e.repeat || /^[bf]$/.test(buttons[focus][1]))) act(buttons[focus][1]);
    } else used = key === 38 || key === 40;
    if (used) e.preventDefault();
  }

  // Some browsers click at this, whatever became of the press.
  document.onkeyup = function (e) {
    if (e.keyCode === 32) e.preventDefault();
  };

  function buttonAt(node) {
    while (node && node.nodeType !== 9) {
      var id = /^b(\d)$/.exec(node.id || '');
      if (id && buttons[Number(id[1])]) return Number(id[1]);
      node = node.parentNode;
    }
    return -1;
  }
  function moveTo(n) {
    if (n < 0 || n === focus) return;
    focus = n;
    paint();
  }

  document.onmousedown = function () {
    litByDown = lights() || now() < litUntil;
  };
  // A remote that points sends a click at OK, and no key.
  document.onclick = function (e) {
    unhush();
    clicked(e);
    goFull();
  };
  function clicked(e) {
    var light = pressed() || litByDown || now() < litUntil;
    litByDown = false;
    litUntil = 0;
    if (panel) {
      if (!panel.has(e.target)) toPanel(function (p) { p.close(); });
      return;
    }
    var n = buttonAt(e.target);
    var bare = n < 0 && !onControl(e.target);
    if (shown === 'play' && hidden) { wake(); if (bare) tapped(); return; }
    if (!light && seekTo(e)) return;
    if (bare && tapped()) return;
    if (light) return;
    if (n < 0) return;
    moveTo(n);
    act(buttons[n][1]);
  }
  function onControl(node) {
    while (node && node.nodeType !== 9) {
      if (/^(A|BUTTON|INPUT|SELECT|TEXTAREA)$/.test(node.tagName || '') || node.id === 'sk') return true;
      node = node.parentNode;
    }
    return false;
  }
  function seekTo(e) {
    var line = document.getElementById('sb');
    if (!line || !line.getBoundingClientRect || !play || !loaded || !ready || (shown !== 'play' && shown !== 'pause')) return false;
    var node = e.target;
    while (node && node !== line) node = node.parentNode;
    var box = line.getBoundingClientRect(), total = play.duration_s || video.duration || 0;
    if (!node || !box.width || !total) return false;
    seekAsked(Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)) * total);
    wake();
    tell();
    show();
    return true;
  }
  function tapped() {
    if (!play || !loaded || !ready || (shown !== 'play' && shown !== 'pause')) return false;
    act('p');
    wake();
    return true;
  }

  /* ── the pointer ── */

  /* A TV's browser may leave its pointer lying mid-screen. The page opens with tv-still on its root
     (tv.html), which hides it on every screen, the app's too: only a real move takes it off, until
     the pointer has lain still for STILL_MS or an arrow is pressed. Nothing else shows or hides it. */
  var STILL_MS = 3000, stillTimer = null;   // the timer runs just while the pointer shows
  function pointerShows() {
    rootClass('tv-still', false);
    clearTimeout(stillTimer);
    stillTimer = setTimeout(pointerHides, STILL_MS);
  }
  function pointerHides() {
    clearTimeout(stillTimer);
    stillTimer = null;
    rootClass('tv-still', true);
  }

  /* A motion remote drifts a few pixels all the time, and a page that changes under a pointer
     tells of a move too: the pointer counts as moved only once it has gone TRAVEL stage pixels
     from where it last did, or, while it shows, NUDGE: more than a held remote drifts. A key
     moves that mark to where the pointer lies, unless it has moved since the key before: some
     sets move it a little at each arrow. Each listener of the page asks of the same event, and
     the first answer holds for them all. */
  var TRAVEL = 20, NUDGE = 12, settledAt = null, lastAt = null, movedSinceKey = false, askedOf = null, travelledAnswer = false;
  function travelled(e) {
    if (e === askedOf) return travelledAnswer;
    askedOf = e;
    if (lastAt && (e.clientX !== lastAt[0] || e.clientY !== lastAt[1])) movedSinceKey = true;
    lastAt = [e.clientX, e.clientY];
    var far = (stillTimer ? NUDGE : TRAVEL) * (Math.min(window.innerWidth / 1920, window.innerHeight / 1080) || 1);
    var dx = settledAt ? e.clientX - settledAt[0] : 0, dy = settledAt ? e.clientY - settledAt[1] : 0;
    travelledAnswer = Boolean(settledAt) && dx * dx + dy * dy >= far * far;
    if (travelledAnswer || !settledAt) settledAt = lastAt;
    return travelledAnswer;
  }
  // What lies under the pointer as a key moves the focus is not the pointer's until it moves; first
  // of all, as the app's own keys go no further. A Back is counted here for the same reason.
  document.addEventListener('keydown', function (e) {
    if (lastAt && !movedSinceKey) settledAt = lastAt;
    movedSinceKey = false;
    var key = codeOf(e);
    if (isBackKey(key)) keyBackAt = now();
    if (key >= 37 && key <= 40) pointerHides();
  }, true);
  document.onmousemove = function (e) {
    if (!travelled(e)) return;
    pointerShows();
    pointed();
    if (shown === 'play') wake();
    moveTo(buttonAt(e.target));
  };
  document.onwheel = document.onmousewheel = pointed;
  document.addEventListener('focus', function (e) {
    var n = buttonAt(e.target);
    if (n < 0 || n === focus) return;
    moveTo(n);
    if (shown === 'play') wake();
  }, true);

  function fit() {
    var scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
    var move = 'translate(' + (window.innerWidth - 1920 * scale) / 2 + 'px,' + (window.innerHeight - 1080 * scale) / 2 + 'px) scale(' + scale + ')';
    stage.style.webkitTransform = move;
    stage.style.transform = move;
    leaving.style.webkitTransform = move;
    leaving.style.transform = move;
    if (notes) {
      notes.style.webkitTransform = move;
      notes.style.transform = move;
    }
    placeCues();
  }
  // The browser's bars coming or going shift where a pointer at rest lies in the page, with or
  // without a move to tell of it: the next move only says where it now is.
  window.onresize = function () {
    lastAt = settledAt = null;
    fit();
  };
  fit();

  /* A browser that turns Back into history.back(), as webOS does, tells of it here: under the app's
     history, which it keeps while one of this page's screens is up. */
  if (window.addEventListener) {
    window.addEventListener('popstate', function () {
      if (!token || shown === 'idle') return;
      // The entry Back took is put back, unless the app's shell already did: Back never leaves the page.
      setTimeout(function () { if (play && shown !== 'idle') keepEntry(); }, 0);
      // A Back key this page already took, which the browser then turned into history.back() too.
      if (now() - backAt < BACK_TWICE_MS) return;
      pressed();
      if (panel) toPanel(function (p) { p.key('back'); });
      else back();
    });
  }
  /* An entry of history under a film or a resume, so that a Back a browser turns into
     history.back() (webOS) comes here as popstate, and never leaves the page. */
  function keepEntry() {
    try {
      if (window.history && history.pushState && !history.state) history.pushState({ mmtv: 1 }, '');
    } catch (e) { /* A browser with no history to keep. */ }
  }
  /* Where the browser hands its media keys to the page this way, as Chromium-based TV browsers do. */
  var session = window.navigator && window.navigator.mediaSession;
  if (session && session.setActionHandler) {
    var SESSION = { play: 'play', pause: 'pause', seekbackward: 'b', seekforward: 'f', nexttrack: 'next', stop: 'stop' };
    for (var action in SESSION) {
      try { session.setActionHandler(action, pressedMedia(SESSION[action])); } catch (e) { /* Not this one. */ }
    }
  }
  function pressedMedia(key) { return function () { pressed(); media(key); }; }

  function begin() {
    token = remembered(KEPT);
    mode = 'boot';
    show();
    if (token) poll();
    else newCode(false);
  }

  /* ── what the TV app's own files (static/js/tv/) are told, and may ask ── */

  var heed = { poll: [], start: [], end: [], mode: [], hold: [], reload: [] };
  var lastPoll = null, lastPollNo = 0, polls = 0;
  function hook(kind, what) {
    if (kind === 'poll') { lastPoll = what; lastPollNo = pollsSent; polls += 1; }
    for (var i = 0; i < heed[kind].length; i++) {
      // What another file throws never stops this page: it goes on as the remote-only screens.
      try { if (kind === 'poll') heed[kind][i](what, pollsSent); else heed[kind][i](what); } catch (e) { /* That file alone is broken. */ }
    }
  }
  function listen(kind) { return function (fn) { heed[kind].push(fn); }; }
  /* A file that loads after the first poll is given it as soon as it has loaded, rather than at
     the next poll, seconds later. */
  function onPoll(fn) {
    heed.poll.push(fn);
    var seen = polls;
    if (lastPoll) setTimeout(function () {
      if (polls === seen) try { fn(lastPoll, lastPollNo); } catch (e) { /* That file alone is broken. */ }
    }, 0);
  }
  function held() {
    for (var i = 0; i < heed.hold.length; i++) {
      try { if (heed.hold[i]()) return true; } catch (e) { /* A broken file holds nothing up. */ }
    }
    return false;
  }

  window.MMTv = { qr: qr };
  window.MMTV = {
    onPoll: onPoll,                  // fn(answer, n), after the page has taken in each poll, the nth sent
    pollsSent: function () { return pollsSent; },
    onPlayStart: listen('start'),    // fn(play), as a new play comes
    onPlayEnd: listen('end'),        // fn(play), as the play goes and nothing plays
    onMode: listen('mode'),          // fn(name), as the page shows another of its screens
    holdReload: listen('hold'),      // fn() true while the app is in use: a new version waits
    onReload: listen('reload'),      // fn(), just before the page loads itself anew for a new version
    mode: function () { return shown; },
    STILL_MS: STILL_MS,              // the pointer hides after this long still
    moved: travelled,                // (mousemove event) whether the pointer itself went somewhere
    esc: esc,                        // text made safe for markup
    initials: initials,              // (name, most): what stands for a face with no picture
    splash: BOOT,                    // the markup of the page's own splash
    tell: function (what) {
      if (what === 'pair') act('n');
      else if (what === 'unpair') act('u');
      else tell();
    },
  };
  if (native() || sources()) begin();
  else { mode = 'old'; show(); }
})();
