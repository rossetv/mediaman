/**
 * core/qr.js — a QR code (byte mode, level M, versions 1 to 10). On MM.qr:
 *
 *   svg(text, label)  its picture, named *label* for a screen reader; '' where *text* is too long
 *   grid(text)        its rows of 0 and 1, or null
 *
 * Written in ES5, for old TVs.
 */
(function (window) {
  'use strict';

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

  // `label` goes into the markup as it stands: the page's own words only.
  function svg(text, label) {
    var rows = qr(text);
    if (!rows) return '';
    var d = '';
    for (var y = 0; y < rows.length; y++) for (var x = 0; x < rows.length; x++) {
      if (rows[y][x]) d += 'M' + (x + 4) + ' ' + (y + 4) + 'h1v1h-1z';
    }
    var side = rows.length + 8;
    return '<div class="qr" role="img" aria-label="' + label + '"><svg viewBox="0 0 ' + side + ' ' + side +
      '" shape-rendering="crispEdges" aria-hidden="true"><path d="' + d + '"/></svg></div>';
  }

  window.MM = window.MM || {};
  window.MM.qr = { svg: svg, grid: qr };
})(window);
