/* Watch: the Storage panel's Activity tab, for admins: how the server is, in a sentence; what
 * needs them, each with the button that mends it; what goes on right now; and the server's three
 * measures, each a line that opens to its past and reads the moment under the finger. Asks
 * /api/activity every two seconds while the tab is on show, and for the past only when it is
 * looked at. Needs watch/core.js, watch/space.js, downloads/list.js and downloading.js.
 *
 *   MMWatch.activity.shown(yes)  the tab is on show, or is not
 *   MMWatch.activity.peek()      asks once, for the count on the tab
 *   MMWatch.activity.refocus(node)  gives it the focus once its line is on show again
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var byId = core.byId;
  var el = core.el;
  var MM = window.MM;
  var icon = MM.dom.icon;

  var pane = byId('space-activity');
  var tab = byId('space-tab-activity');
  if (!pane || !tab) return;

  var EVERY = 2000;
  var TRY_SEEN_MS = 600; // a Try again shows that it asks, however quick the answer
  var HUNG_MS = 15000; // an answer later than this is none: the server's own reading takes some 2 s
  var PRESS_HUNG_MS = 40000; // it gives NZBGet 25 s to answer a check
  var SAID_MS = 30000; // how long a line says what a press got for an answer
  var LOST_AFTER = 2; // asks in a row that fail before mediaman is said to be out of reach
  var KNOWN_MS = 2 * 60 * 1000; // how old an answer may be to be shown while a new one comes
  var REREAD_MS = 10 * 60 * 1000; // the past on show is read anew this often: readings carry it on meanwhile
  var KEEP_S = 30; // seconds between the readings kept to carry the past on
  var DONE_MS = 20000; // how long a press that was taken may be in showing: NZBGet says so some seconds later
  var SLIDE_MS = 340; // what an answer moves has come to a stop
  var LIFTED_MS = 100; // the click of a finger comes a little after it has lifted
  var FEW = 5; // lines of what needs an admin, before "Show n more"
  var MIB = 1024 * 1024;

  var PERIODS = [
    { id: 'minute', name: 'Minute', span: 60 },
    { id: '1h', name: 'Hour', span: 3600 },
    { id: '24h', name: 'Day', span: 86400 },
    { id: '7d', name: 'Week', span: 7 * 86400 },
    { id: '30d', name: 'Month', span: 30 * 86400 }
  ];
  /* Each measure, and who it is cut by, from the bottom of its graph up. */
  var MEASURES = [
    { id: 'net', name: 'Internet', cut: ['dl', 'plex', 'mm'] },
    { id: 'cpu', name: 'Processor', cut: ['dl', 'plex', 'mm', 'other'] },
    { id: 'mem', name: 'Memory', cut: ['dl', 'plex', 'mm', 'other'] }
  ];
  /* What a button says while its press is on its way, and beside it where nothing came of that. */
  var PRESSES = {
    retry: { doing: 'Trying…', still: 'Still no answer. Start NZBGet on the machine it runs on.' },
    resume: { doing: 'Resuming…', still: 'NZBGet is still paused.' }
  };
  var WHO = { dl: 'Downloads', plex: 'Plex', mm: 'mediaman', other: 'The rest' };
  var NET_STEPS = [5, 10, 20, 40, 60, 80, 100, 150, 200, 500, 1024, 2048, 5120].map(function (n) { return n * MIB; });

  var on = false; // the tab is on show
  var gen = 0; // moves whenever what is on its way is no longer wanted
  var timer = null;
  var data = null; // the newest answer
  var cameAt = 0;
  var touched = false; // a finger or a mouse button is down on it, or was just now
  var lifting = null;
  var owing = false; // an answer came meanwhile, and is not drawn yet
  var stepMs = EVERY; // the time between the last two answers
  var fails = 0; // in a row
  var conn = ''; // '', 'lost', 'hung': takes requests and answers none, or 'out': signed out
  var live = []; // the last minute's points
  var tail = []; // points kept since the page opened, to carry the past on to now
  var past = {}; // by period: { state: 'wait' | 'ok' | 'failed', points, step, since, at }
  var trying = false; // Try again, beside the verdict, is on its way
  var words = null; // MM.settings.downloadingWords, once asked for

  var N = null; // the nodes that are written over
  var wasOk = null;
  var all = false; // every line of what needs an admin
  var busy = {}; // the entries whose button is at work, by id: until when, once it was answered
  var said = {}; // what an entry's button got for an answer, by id: { text, until }
  var owed = null; // what had the focus as the panel was left, until its line is on show again
  var open = ''; // the open measure
  var period = PERIODS[1];
  var spot = null; // the point under the finger, in the open measure

  function calm() { return core.reduceMotion(); }
  function known(v) { return typeof v === 'number' && isFinite(v); }
  function text(node, to) { MM.dom.setText(node, to); }
  function measure(id) { return MEASURES.filter(function (m) { return m.id === id; })[0]; }

  /* ── Words ── */

  function rate(b) {
    var mb = b / MIB;
    if (mb >= 1000) return (mb / 1024).toFixed(1).replace('.0', '') + ' GB/s';
    if (mb >= 9.95) return Math.round(mb) + ' MB/s';
    if (mb >= 0.95) return mb.toFixed(1).replace('.0', '') + ' MB/s';
    // To the ten, so that a line nobody uses stands still.
    return b < 500 ? '0' : Math.max(1, Math.round(b / 10240)) * 10 + ' KB/s';
  }

  function share(n) {
    return n > 0 && n < 0.1 ? '<0.1%' : n < 9.95 ? n.toFixed(1).replace('.0', '') + '%' : Math.round(n) + '%';
  }

  /* A measure's figure at a point, or one part's; "–" is not known, never 0. */
  function figure(id, part, p) {
    var v = p[id] && p[id][part];
    if (!known(v)) return '–';
    return id === 'net' ? rate(v) : part === 'total' ? Math.round(v) + '%' : share(v);
  }

  function hm(at) { return new Date(at * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }

  /* When a point was, for a period's readings: "12 seconds ago", "21:30", "Yesterday, 21:30". */
  function when(at, now, span) {
    var ago = Math.round(now - at);
    if (span <= 60) return ago < 2 ? 'Now' : ago + ' seconds ago';
    if (ago < 45) return 'Now';
    var day = function (d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); };
    var then = new Date(at * 1000);
    var days = Math.round((day(new Date(now * 1000)) - day(then)) / 86400000);
    if (!days) return span <= 3600 ? hm(at) : 'Today, ' + hm(at);
    if (days === 1) return 'Yesterday, ' + hm(at);
    var said2 = days < 7 ? { weekday: 'long' } : { weekday: 'short', day: 'numeric', month: 'short' };
    return then.toLocaleDateString('en-GB', said2).replace(',', '') + ', ' + hm(at);
  }

  function agoWords(ms) {
    var minutes = Math.round(ms / 60000);
    return minutes < 1 ? 'a moment ago' : minutes < 60 ? core.plural(minutes, 'minute') + ' ago'
      : core.plural(Math.round(minutes / 60), 'hour') + ' ago';
  }

  /* ── The lines ── */

  /* The sign of a line: of its kind, or of what its problem is about. */
  function signOf(entry, needs) {
    var p = entry.kind === 'problem' && entry.problems && entry.problems[0];
    if (p) {
      if (/_(login|key|password_unreadable|key_unreadable)$/.test(p.code)) return 'i-lock';
      if (p.code === 'nzbget_paused') return 'i-pause';
      if (p.code === 'nzbget_no_history') return 'i-clock-rotate-left';
      if (/^nzbget_(news|no_news)/.test(p.code)) return 'i-globe';
      if (p.about === 'nzbget') return 'i-arrow-down';
      if (p.about === 'indexer' || /indexer/.test(p.code)) return 'i-magnifying-glass';
      if (p.code === 'not_moved_over') return 'i-right-from-bracket';
      return /^(folder|library|may_not|no_folder)/.test(p.code) ? 'i-folder-tree' : 'i-triangle-exclamation';
    }
    return {
      stuck: 'i-arrow-down', downloading: 'i-arrow-down', starting: 'i-arrow-down', off: 'i-arrow-down',
      on_hold: 'i-pause', looking: 'i-magnifying-glass', disk: 'i-hard-drive', plex_away: 'i-eye', scan: 'i-folder-tree', ai: 'i-sparkles'
    }[entry.kind] || (needs ? 'i-triangle-exclamation' : 'i-circle-info');
  }

  /* Where a line or its button leads: the attributes of its link, or null. */
  function way(to) {
    if (!to) return null;
    if (to === 'downloads') return { href: '/?dl=1', 'data-dl-open': '' };
    if (to === '/storage') return { href: to, 'data-space-go': 'storage' };
    if (to.charAt(0) === '/') return core.safePath(to) ? { href: to } : null;
    return { href: '/?you=' + to };
  }

  function firstOf(sentences) { return (/^.*?[.!?](?=\s|$)/.exec(sentences || '') || [sentences || ''])[0]; }

  /* What the server says of a problem, in Settings' own words; its place, where Settings has one. */
  function lineOf(entry, needs) {
    var p = !entry.title && entry.problems && entry.problems[0];
    var its = p && (words ? words.problem(p, data.settings || {}) : { title: 'Something needs a look', text: p.text });
    var line = {
      k: entry.id,
      id: entry.id,
      act: '',
      sign: signOf(entry, needs),
      look: needs ? 'is-need' : entry.kind === 'ai' ? 'is-ai' : entry.live ? 'is-live' : '',
      title: its ? its.title : entry.title || '',
      why: its ? its.brief || its.text || '' : entry.why || '',
      whole: true, // nothing else says the rest of it
      value: entry.rate >= 500 ? rate(entry.rate) : '',
      way: way(entry.to || (its && its.to) || (entry.more && entry.more.to))
    };
    // Titles it only counts, listed elsewhere than its button leads.
    if (needs && entry.more && entry.more.to !== entry.to) line.more = entry.more;
    var b = needs && entry.button;
    if (b && (b.act !== 'go' || line.way)) {
      line.act = b.act;
      line.busy = !!busy[entry.id];
      line.label = line.busy ? PRESSES[b.act].doing : b.label;
      if (said[entry.id]) line.why = said[entry.id].text;
    }
    if (line.way && !entry.whole && (!line.act || line.act === 'go')) {
      line.whole = false;
      if (its && !its.brief) line.why = firstOf(its.text);
    }
    return line;
  }

  /* Who is watching, a line for each. */
  function watchers() {
    var taken = {};
    return data.sessions.map(function (s) {
      var k = 'watch:' + [s.user, s.device, s.title].join('|');
      while (taken[k]) k += '+';
      taken[k] = true;
      return {
        k: k,
        title: s.title || 'A title',
        poster: s.poster || '',
        show: / · (S\d|Season )/.test(s.title || ''),
        why: s.own ? 'Playing in mediaman'
          : [s.user || 'Someone', s.device || 'A player', s.paused ? 'paused' : s.transcode && 'converting'].filter(Boolean).join(' · '),
        value: s.local === false && !s.own ? 'Away' : ''
      };
    });
  }

  function make(line) {
    var li = el('li', 'act-row');
    var pressed = !line.act && line.way;
    var row = el(pressed ? 'a' : 'div', 'act-row__in');
    row.append(el('span', 'act-row__lead'), el('span', 'act-text', [el('b'), el('small')]), el('span', 'act-row__v'));
    if (pressed) row.append(icon('i-chevron-right'));
    li.append(row);
    if (line.act) li.append(el('span', 'act-row__b'));
    return li;
  }

  /* What a line is built as; one that changes it is another line. */
  function shapeOf(line) { return line.act ? 'button' : line.way ? 'link' : 'plain'; }

  function write(node, name, value) {
    if (value === null) node.removeAttribute(name);
    else if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  }

  function fill(li, line) {
    li._id = line.id;
    var row = li.firstChild;
    var lead = row.firstChild;
    var look = JSON.stringify([line.sign, line.look, line.poster, line.sign ? '' : line.title]);
    if (lead._look !== look) {
      lead._look = look;
      var art = line.sign ? el('span', 'act-sign' + (line.look ? ' ' + line.look : ''), icon(line.sign))
        : MM.downloads.poster(line.title, line.show ? 'show' : 'film', line.poster, 'act-poster');
      lead.replaceChildren(art);
    }
    var both = row.childNodes[1];
    text(both.firstChild, line.title);
    var small = both.lastChild;
    var says = JSON.stringify([line.why, line.more]);
    if (small._says !== says) {
      small._says = says;
      small.replaceChildren(line.why);
      if (line.more) small.append(line.why ? ' ' : '', el('a', '', line.more.label, way(line.more.to)));
      small.hidden = !line.why && !line.more;
    }
    li.classList.toggle('is-whole', !!(line.whole || line.more));
    var v = row.childNodes[2];
    text(v, line.value || '');
    v.hidden = !line.value;
    if (!line.act) {
      if (line.way) Object.keys(line.way).forEach(function (a) { write(row, a, line.way[a]); });
      return;
    }
    var box = li.lastChild;
    var kind = JSON.stringify([line.act, line.way]);
    if (box._kind !== kind) {
      box._kind = kind;
      var goes = line.act === 'go';
      var b = el(goes ? 'a' : 'button', 'btn btn--secondary btn--sm', el('span'), goes ? line.way : { type: 'button', 'data-press': line.act });
      box.replaceChildren(b);
    }
    var btn = box.firstChild;
    text(btn.firstChild, line.label);
    write(btn, 'aria-label', line.label + ': ' + line.title);
    rest(btn, line.busy);
  }

  /* A button whose press was taken: it keeps the focus, and takes no other. */
  function rest(btn, yes) {
    write(btn, 'aria-busy', yes ? 'true' : null);
    write(btn, 'aria-disabled', yes ? 'true' : null);
  }

  /* A list read again keeps its rows; the focus of one that has gone goes to the next, or to the verdict. */
  function rows(ul, lines, quiet) {
    var at = document.activeElement;
    var held = at && ul.contains(at) ? at.closest('li') : null;
    var was = held ? Array.prototype.indexOf.call(ul.children, held) : -1;
    lines.forEach(function (line) { line.k += ' ' + shapeOf(line); });
    MM.downloads.flow(ul, lines, make, fill, quiet);
    if (!held || (held.isConnected && !held._gone && held.contains(document.activeElement))) return;
    var left = Array.prototype.filter.call(ul.children, function (li) { return !li._gone && li.querySelector('a, button'); });
    var next = held._gone || !held.isConnected ? left[Math.min(was, left.length - 1)] : held;
    (next ? next.querySelector('a, button') : N.title).focus({ preventScroll: true });
  }

  function fold(node, yes, quiet) {
    if (node.classList.contains('is-on') === yes) return;
    if (quiet) node.classList.add('is-now');
    node.classList.toggle('is-on', yes);
    node.inert = !yes;
    if (quiet) { void node.offsetWidth; node.classList.remove('is-now'); }
  }

  /* ── The past ── */

  function pastOf(p) { return past[p.id] || {}; }

  /* A period's points, up to now. */
  function points(p) {
    if (p.id === 'minute') return live;
    var h = pastOf(p).points || [];
    var last = h.length ? h[h.length - 1].at : 0;
    return h.concat(tail.filter(function (t) { return t.at > last && t.at < data.point.at; }), data.point);
  }

  /* How far apart two points may be with nothing missing between them. */
  function gap(p) { return p.id === 'minute' ? 4 * EVERY / 1000 : 2.5 * Math.max(KEEP_S, pastOf(p).step || KEEP_S); }

  /* The stretches a line is drawn through, as [x, low, high]: a hole ends one. */
  function runs(pts, box, low, high) {
    var out = [];
    var run = null;
    var last = null;
    pts.forEach(function (p) {
      if (p.at < box.start - box.gap) return;
      var top = high(p);
      if (top === null || (last && p.at - last.at > box.gap)) run = null;
      last = p;
      if (top === null) return;
      if (!run) out.push(run = []);
      var y = function (v) { return box.h - Math.min(1, v / box.max) * box.h; };
      run.push([(p.at - box.start) / (box.end - box.start) * box.w, y(low(p)), y(top)]);
    });
    return out;
  }

  function curve(run, i) {
    return run.map(function (p, n) {
      if (!n) return p[0].toFixed(1) + ' ' + p[i].toFixed(1);
      var was = run[n - 1];
      var mid = ((p[0] + was[0]) / 2).toFixed(1);
      return 'C' + mid + ' ' + was[i].toFixed(1) + ' ' + mid + ' ' + p[i].toFixed(1) + ' ' + p[0].toFixed(1) + ' ' + p[i].toFixed(1);
    }).join('');
  }

  function lineOver(list) { return list.map(function (r) { return 'M' + curve(r, 2); }).join(''); }
  function areaOf(list) {
    return list.map(function (r) { return 'M' + curve(r, 2) + 'L' + curve(r.slice().reverse(), 1) + 'Z'; }).join('');
  }

  /* An edge is drawn only where there is something under it: a sliver's would hide what lies below. */
  function thick(list) {
    var out = [];
    list.forEach(function (r) {
      var part = [];
      r.concat(null).forEach(function (q) {
        if (q && q[1] - q[2] > 1.6) { part.push(q); return; }
        if (part.length > 1) out.push(part);
        part = [];
      });
    });
    return out;
  }

  function total(id) { return function (p) { return p[id] && known(p[id].total) ? p[id].total : null; }; }
  function nought() { return 0; }

  function scale(id, pts) {
    if (id !== 'net') return 100;
    var most = Math.max.apply(null, pts.map(total(id)).concat(0)) * 1.08;
    return NET_STEPS.filter(function (n) { return n >= most; })[0] || most;
  }

  function shape(tag, attrs) {
    var n = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    return n;
  }

  /* The last hour, in one colour, no bigger than a word. */
  function drawSpark(m) {
    var pts = points(PERIODS[1]);
    var few = pts.filter(function (p, i) { return i % 3 === 0 || i === pts.length - 1; });
    var end = data.point.at;
    var box = { start: end - 3600, end: end, w: 72, h: 24, max: scale(m.id, pts), gap: gap(PERIODS[1]) * 2 };
    var list = runs(few, box, nought, total(m.id));
    m.area.setAttribute('d', areaOf(list));
    m.line.setAttribute('d', lineOver(list));
  }

  /* Who a measure is cut by: all but those whose figures nothing gives, now or in the period. */
  function parts(m, pts) {
    var from = { dl: m.id === 'net' ? 'nzbget' : 'docker', plex: 'plex', mm: m.id === 'mem' ? 'docker' : '', other: 'plex' };
    return m.cut.filter(function (k) {
      return data.sources[from[k]] !== 'off' ||
        pts.some(function (p) { return p[m.id] && known(p[m.id][k]); });
    });
  }

  /* The open measure's graph. While a point of it is read it stands still. */
  function drawGraph(m, tick) {
    var g = m.graph;
    var state = period.id === 'minute' ? 'ok' : pastOf(period).state || 'wait';
    var w = g.box.clientWidth;
    var h = g.box.clientHeight - 16;
    if (!w || h <= 0) return;
    var pts = points(period);
    var seen = pts.some(function (p) { return total(m.id)(p) !== null; });
    var none = state === 'failed' ? ' ' : state === 'wait' ? '' : seen ? '' : m.id !== 'net' && data.sources.plex !== 'ok'
      ? 'Can’t be seen without Plex' : 'Nothing recorded yet';
    text(g.msg, none.trim());
    g.node.classList.toggle('is-wait', state === 'wait');
    g.node.classList.toggle('is-none', !!none);
    if (state === 'failed') {
      if (!g.fail) {
        g.fail = el('div', 'act-graph__fail', [el('span', '', 'The past didn’t load.'),
          el('button', 'btn btn--secondary btn--sm', 'Try again', { type: 'button', 'data-press': 'past' })]);
        // Beside the graph, not in it: a slider holds no button.
        g.node.parentNode.insertBefore(g.fail, g.node.nextSibling);
        MM.dom.placed(g.fail);
      }
    } else if (g.fail) {
      if (g.fail.contains(document.activeElement)) g.node.focus({ preventScroll: true });
      g.fail.remove();
      g.fail = null;
    }
    drawAxis(m);
    if (state === 'wait') return;
    var same = g.drawn === period.id;
    var was = g.end;
    g.end = data.point.at;
    g.w = w;
    // The scale only grows while one looks.
    g.max = same ? Math.max(g.max, scale(m.id, pts)) : scale(m.id, pts);
    g.drawn = period.id;
    g.svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    var box = { start: g.end - period.span, end: g.end, w: w, h: h - 1, max: g.max, gap: gap(period) };
    var under = [];
    var keys = none ? [] : parts(m, pts);
    m.cut.forEach(function (k) {
      var below = under.slice();
      var low = function (p) { return below.reduce(function (sum, b) { return sum + (known(p[m.id][b]) ? p[m.id][b] : 0); }, 0); };
      var list = keys.indexOf(k) < 0 ? [] : runs(pts, box, low, function (p) {
        // A part that is not known is not drawn: what it used is in the rest.
        return total(m.id)(p) === null || !known(p[m.id][k]) ? null : low(p) + p[m.id][k];
      });
      under.push(k);
      g.areas[k].setAttribute('d', areaOf(list));
      g.lines[k].setAttribute('d', lineOver(thick(list)));
    });
    text(g.maxSay, m.id === 'net' ? rate(g.max) : '100%');
    if (calm() || !g.svg.animate) return;
    if (tick && same && period.id === 'minute' && g.end - was < 4 * EVERY / 1000) {
      // The minute slides on, from wherever the slide before it has got to.
      var left = g.slide && g.slide.playState === 'running' ? g.by * (1 - g.slide.currentTime / g.ms) : 0;
      if (g.slide) g.slide.cancel();
      g.by = left + (g.end - was) / period.span * w;
      g.ms = stepMs;
      g.slide = g.svg.animate([{ transform: 'translateX(' + g.by.toFixed(1) + 'px)' }, { transform: 'none' }], { duration: g.ms, easing: 'linear' });
    } else if (!same) {
      if (g.slide) g.slide.cancel();
      g.svg.animate([{ opacity: 0.15 }, { opacity: 1 }], { duration: 220, easing: 'ease-out' });
    }
  }

  /* What stands under the graph: when it starts, its middle, now. */
  function drawAxis(m) {
    var end = data.point.at;
    var day = function (opts) { return function (at) { return new Date(at * 1000).toLocaleDateString('en-GB', opts); }; };
    var word = {
      minute: function (at) { return Math.round(end - at) + ' s ago'; },
      '1h': hm, '24h': hm, '7d': day({ weekday: 'long' }), '30d': day({ day: 'numeric', month: 'short' })
    }[period.id];
    text(m.axis.children[0], word(end - period.span));
    text(m.axis.children[1], word(end - period.span / 2));
  }

  /* The point under a place on the graph: null is now, and one with nothing near it says so. */
  function near(m, x) {
    var g = m.graph;
    var box = g.box.getBoundingClientRect();
    if (!g.end || x > box.right - 4) return null;
    var end = g.end;
    var at = end - period.span * (1 - Math.max(0, x - box.left) / box.width);
    var pts = points(period).filter(function (p) { return p.at <= end; });
    var best = pts.reduce(function (a, b) { return !a || Math.abs(b.at - at) < Math.abs(a.at - at) ? b : a; }, null);
    if (!best || Math.abs(best.at - at) > gap(period)) return { at: at, gone: true };
    return best.at >= end - 1 ? null : best;
  }

  /* Read a moment: a mouse over the graph, a finger along it, or the arrow keys. */
  function reads(m) {
    var node = m.graph.node;
    var down = false;
    var can = function () { return open === m.id && (period.id === 'minute' || pastOf(period).state === 'ok'); };
    var to = function (p) {
      spot = can() ? p : null;
      read(m);
      // It has stood still meanwhile.
      if (!spot && can()) drawGraph(m, false);
    };
    node.addEventListener('pointerdown', function (e) { down = true; if (e.pointerType !== 'mouse') to(near(m, e.clientX)); });
    node.addEventListener('pointermove', function (e) { if (e.pointerType === 'mouse' || down) to(near(m, e.clientX)); });
    var up = function (e) { down = false; if (e.pointerType !== 'mouse' || e.type === 'pointerleave') to(null); };
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(function (type) { node.addEventListener(type, up); });
    node.addEventListener('blur', function () { if (spot) to(null); });
    node.addEventListener('keydown', function (e) {
      var by = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -10, PageUp: 10, Home: -Infinity, End: Infinity }[e.key];
      if (!by || !can()) return;
      e.preventDefault();
      var end = m.graph.end;
      var pts = points(period).filter(function (p) { return p.at >= end - period.span && p.at <= end; });
      var last = pts.length - 1;
      var i = spot ? pts.findIndex(function (p) { return p.at >= spot.at; }) : last;
      var n = Math.max(0, Math.min(last, i + by));
      to(n === last ? null : pts[n]);
    });
  }

  /* ── The measures ── */

  function note(m) {
    if (m.id === 'net') return data.sources.nzbget === 'down' ? ['Downloads can’t be seen, so they aren’t counted.'] : since();
    var docker = data.sources.docker;
    if (docker === 'off') return ['Downloads count as the rest here.', 'Tell them apart', 'settings/integrations/docker'];
    if (docker === 'down') return ['Docker isn’t answering, so downloads count as the rest.'];
    if (m.id === 'mem' && docker === 'ok' && !known(data.mem_total)) {
      return ['Docker doesn’t say how much memory there is, so downloads count as the rest.'];
    }
    var late = since();
    if (late.length || m.id !== 'mem' || !known(data.mem_total) || !known(data.point.mem.total)) return late;
    var gb = data.mem_total / MIB / 1024;
    return [((100 - data.point.mem.total) / 100 * gb).toFixed(1) + ' of ' + Math.round(gb) + ' GB free'];
  }

  function since() {
    var h = pastOf(period);
    var from = data.point.at - period.span * 0.975;
    return period.id !== 'minute' && h.state === 'ok' && known(h.since) && h.since > from
      ? ['Kept since ' + when(h.since, data.point.at, 3600) + '. It fills up as time goes by.'] : [];
  }

  /* A measure's own line reads the moment under the finger, else now. */
  function read(m) {
    var here = open === m.id && spot;
    var p = here || data.point;
    var why = here ? when(p.at, m.graph.end, period.span) + ' · ' + (p.gone || !p.why ? 'Nothing recorded' : p.why[m.id])
      : (data.why && data.why[m.id]) || '';
    text(m.why, why);
    text(m.value, figure(m.id, 'total', p));
    if (open !== m.id) return;
    var keys = parts(m, points(period));
    var shown = keys.join();
    if (m.keys._shown !== shown) {
      m.keys._shown = shown;
      m.keys.replaceChildren.apply(m.keys, keys.map(function (k) {
        return el('li', '', [el('i', 'act-k--' + k), el('span', '', m.id === 'net' && k === 'plex' ? 'Watching' : WHO[k]), el('b')]);
      }));
    }
    keys.forEach(function (k, i) { text(m.keys.children[i].lastChild, figure(m.id, k, p)); });
    var n = note(m);
    var sig = n.join('|');
    if (m.note._said !== sig) {
      m.note._said = sig;
      m.note.replaceChildren(n[0] || '');
      if (n[1]) m.note.append(' ', el('a', '', n[1], way(n[2])));
    }
    var g = m.graph;
    g.x.classList.toggle('is-on', !!here);
    var f = here ? 1 - (g.end - p.at) / period.span : 1;
    if (here) g.x.style.transform = 'translateX(' + Math.min(g.w - 1, Math.max(0, f * g.w)).toFixed(1) + 'px)';
    write(g.node, 'aria-valuenow', String(Math.max(0, Math.round(f * 100))));
    write(g.node, 'aria-valuetext', [here ? '' : 'Now', figure(m.id, 'total', p), why].filter(Boolean).join(', '));
  }

  function toggle(id) {
    var was = open;
    open = open === id ? '' : id;
    spot = null;
    MEASURES.forEach(function (m) {
      var yes = m.id === open;
      m.node.classList.toggle('is-open', yes);
      write(m.top, 'aria-expanded', String(yes));
      fold(m.fold, yes);
    });
    if (was) read(measure(was));
    if (!open) return;
    choose(period);
    setTimeout(function () {
      if (on && open === id) measure(id).node.scrollIntoView({ block: 'nearest', behavior: calm() ? 'auto' : 'smooth' });
    }, core.tokenMs('--dur-slow', 250) + 10);
  }

  function choose(p) {
    period = p;
    spot = null;
    MEASURES.forEach(function (m) {
      m.seg.style.setProperty('--i', PERIODS.indexOf(p));
      Array.prototype.forEach.call(m.seg.querySelectorAll('button'), function (b, i) {
        write(b, 'aria-checked', String(PERIODS[i] === p));
        b.tabIndex = PERIODS[i] === p ? 0 : -1;
      });
    });
    loadPast(p);
    paintOpen(false);
  }

  function paintOpen(tick) {
    if (!open || !data) return;
    var m = measure(open);
    if (!spot) drawGraph(m, tick);
    read(m);
  }

  /* Ask for a period's past, unless what is held of it is new enough. */
  function loadPast(p) {
    if (p.id === 'minute') return;
    var h = past[p.id];
    if (h && (h.state === 'wait' || (h.state === 'ok' && Date.now() - h.at < Math.max(60, h.step) * 1000))) return;
    var held = h && h.state === 'ok' ? h : null;
    if (!held) past[p.id] = { state: 'wait' };
    else held.at = Date.now(); // asked for now, and shown until the new one comes
    var mine = past[p.id];
    request('get', '/api/activity/history?period=' + p.id, HUNG_MS).then(function (got) {
      if (past[p.id] !== mine) return;
      past[p.id] = { state: 'ok', points: got.points, step: got.step, since: got.since, at: Date.now() };
    }, function () {
      if (past[p.id] === mine && !held) past[p.id] = { state: 'failed' };
    }).then(function () {
      if (!data || !N) return;
      if (p === PERIODS[1]) MEASURES.forEach(drawSpark);
      if (p === period) paintOpen(false);
    });
  }

  /* ── The page ── */

  function build() {
    pane.textContent = '';
    N = {};
    N.word = el('span', 'act-title');
    var tick = shape('svg', { viewBox: '0 0 20 20', 'aria-hidden': 'true' });
    tick.append(shape('path', { d: 'M5.2 10.4l3.2 3.2 6.4-7' }));
    N.title = el('h2', '', [el('span', 'act-tick', tick), N.word], { tabindex: '-1' });
    N.line = el('p');
    N.again = el('button', 'btn btn--primary btn--sm act-again', el('span'), { type: 'button', 'data-press': 'again', hidden: '' });
    N.needs = el('ul', 'act-list');
    N.more = el('button', 'act-more', [el('span'), icon('i-chevron-down')], { type: 'button', 'data-press': 'more', hidden: '' });
    N.needsFold = el('section', 'act-fold', el('div', '', el('div', 'yo-group', [N.needs, N.more])), { 'aria-label': 'Needs you' });
    N.now = el('ul', 'yo-group act-list');
    N.nowFold = el('section', 'act-fold', el('div', '', [el('h3', 'yo-group__head', 'Right now'), N.now]));
    N.needsFold.inert = N.nowFold.inert = true;
    N.skel = el('div', 'act-skel', [el('span', 'skel'), el('span', 'skel'), el('span', 'skel'), el('span', 'skel'), el('span', 'sr-only', 'Loading')], { 'aria-busy': 'true' });
    N.head = el('header', 'act-head', [N.title, N.line, N.again], { 'aria-live': 'polite' });
    N.body = el('div', 'act-body', [N.needsFold, N.nowFold,
      el('section', '', [el('h3', 'yo-group__head', 'The server'), el('div', 'yo-group', MEASURES.map(buildMeasure))])]);
    pane.append(el('div', 'act', [N.skel, N.head, N.body]));
    MEASURES.forEach(function (m) {
      reads(m);
      if (window.ResizeObserver) new ResizeObserver(function () { if (on && open === m.id && !spot) paintOpen(false); }).observe(m.graph.box);
    });
  }

  function buildMeasure(m) {
    m.why = el('small');
    m.value = el('span', 'act-m__v');
    m.area = shape('path', { class: 'act-spark__area' });
    m.line = shape('path', { class: 'act-spark__line' });
    var spark = shape('svg', { viewBox: '0 -1 72 26', width: 72, height: 26, 'aria-hidden': 'true' });
    spark.append(m.area, m.line);
    m.top = el('button', 'act-m__top', [el('span', 'act-text', [el('b', '', m.name), m.why]), el('span', 'act-m__spark', spark), m.value,
      icon('i-chevron-down')], { type: 'button', 'aria-expanded': 'false', 'aria-controls': 'act-' + m.id, 'data-measure': m.id });
    m.seg = el('div', 'act-seg', [el('span', 'act-seg__thumb', null, { 'aria-hidden': 'true' })].concat(PERIODS.map(function (p) {
      return el('button', '', p.name, { type: 'button', role: 'radio', 'data-period': p.id });
    })), { role: 'radiogroup', 'aria-label': 'How far back' });
    var svg = shape('svg', { 'aria-hidden': 'true', preserveAspectRatio: 'none' });
    var g = m.graph = { svg: svg, areas: {}, lines: {}, max: 0, x: el('i', 'act-graph__x'), maxSay: el('span', 'act-graph__max'), msg: el('span', 'act-graph__msg') };
    m.cut.forEach(function (k) {
      g.areas[k] = shape('path', { class: 'act-area act-k--' + k });
      g.lines[k] = shape('path', { class: 'act-line act-k--' + k });
      svg.append(g.areas[k], g.lines[k]);
    });
    g.box = el('div', 'act-graph__box', [svg, el('i', 'act-graph__top'), el('i', 'act-graph__half'), g.maxSay, g.msg, g.x]);
    g.node = el('div', 'act-graph', g.box, { role: 'slider', tabindex: '0', 'aria-label': m.name + ', move through time', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': '100' });
    m.axis = el('div', 'act-axis', [el('span'), el('span'), el('span', '', 'Now')], { 'aria-hidden': 'true' });
    m.keys = el('ul', 'act-keys');
    m.note = el('p', 'act-note');
    m.fold = el('div', 'act-fold', el('div', '', el('div', 'act-m__in', [m.seg, el('div', 'act-m__graph', [g.node]), m.axis, m.keys, m.note])), { id: 'act-' + m.id });
    m.fold.inert = true;
    m.node = el('div', 'act-m', [m.top, m.fold]);
    return m.node;
  }

  function verdict() {
    if (conn === 'out') return { title: 'You’re signed out', line: 'Sign in to see what the server is doing.', button: 'Sign in' };
    if (conn === 'lost') {
      return { title: 'Can’t reach mediaman', button: 'Try again',
        line: data ? 'This is how it was ' + agoWords(Date.now() - cameAt) + '.' : 'Check the connection and try again.' };
    }
    if (conn === 'hung') {
      return { title: 'Can’t tell just now', button: 'Try again',
        line: 'mediaman isn’t answering.' + (data ? ' This is how it was ' + agoWords(Date.now() - cameAt) + '.' : '') };
    }
    return data.verdict;
  }

  /* Nothing moves under a finger or a button that is down: what comes meanwhile is drawn once it is lifted. */
  function press() {
    clearTimeout(lifting);
    lifting = null;
    touched = true;
  }

  /* A lift that was never heard, as of a finger still down when the page went, holds nothing up. */
  function letGo() {
    clearTimeout(lifting);
    lifting = null;
    touched = owing = false;
  }

  function lift() {
    if (!touched || lifting) return;
    lifting = setTimeout(function () {
      lifting = null;
      touched = false;
      if (!owing) return;
      owing = false;
      if (on) paint(false);
    }, LIFTED_MS);
  }

  /* *draw* moves what is on show: no press that was not meant for it takes effect. *how*, as for MM.dom.moving. */
  function moves(how, draw) {
    var still = MM.dom.moving(how, pane);
    draw();
    if (calm()) still(); else setTimeout(still, SLIDE_MS);
  }

  /* All that takes room, in its order. */
  function shapeNow() {
    var of = function (line) { return [line.k, line.title, line.why, line.more]; };
    return JSON.stringify([verdict(), conn, data && [data.needs.map(function (e) { return of(lineOf(e, true)); }),
      watchers().map(of), data.now.map(function (e) { return of(lineOf(e, false)); })]]);
  }

  /* *quiet*: as it is, with nothing on the move. */
  function paint(tick, quiet) {
    if (touched) { owing = true; return; }
    if (!N) build();
    var drawn = function () { draw(tick, quiet); };
    if (!data && !conn) { drawn(); return; }
    var shape = shapeNow();
    if (quiet || shape === N.shape) drawn(); else moves(undefined, drawn);
    N.shape = shape;
  }

  function draw(tick, quiet) {
    var first = quiet || !N.skel.hidden;
    var blank = !data && !conn;
    N.skel.hidden = !blank;
    N.head.hidden = blank;
    N.body.hidden = !data || conn === 'out';
    if (conn && N.body.contains(document.activeElement)) N.title.focus({ preventScroll: true });
    N.body.inert = !!conn;
    if (blank) return;
    var v = verdict();
    if (N.word.textContent !== v.title) {
      N.word.textContent = v.title;
      if (!first && !calm() && N.word.animate) N.word.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200 });
    }
    // The tick draws itself only where the last thing was mended under one's eyes.
    N.title.classList.toggle('is-ok', !!v.ok);
    N.title.classList.toggle('is-drawn', !!v.ok && (wasOk === false || (N.title.classList.contains('is-drawn') && wasOk)));
    wasOk = conn ? null : !!v.ok;
    text(N.line, v.line || '');
    N.again.hidden = !v.button;
    text(N.again.firstChild, trying && conn !== 'out' ? PRESSES.retry.doing : v.button || '');
    rest(N.again, trying);
    if (!data || conn === 'out') return;
    // What has only just come is not what a finger on its way meant.
    if (first && !quiet) MM.dom.placed(N.body);
    if (first && !quiet && !calm() && N.body.animate) N.body.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200 });
    paintNeeds(first);
    var now = watchers().concat(data.now.map(function (e) { return lineOf(e, false); }));
    // The last line fades with its box.
    fold(N.nowFold, now.length > 0, first);
    if (now.length) rows(N.now, now, first);
    MEASURES.forEach(function (m) { if (m.id !== open) read(m); });
    paintOpen(tick);
    giveBack();
  }

  function giveBack() {
    var node = owed;
    if (!node || conn) return;
    owed = null;
    var at = document.activeElement;
    if (at !== document.body && !at.contains(pane)) return; // the person has gone on
    (node.isConnected && !node.closest('[inert]') ? node : N.title).focus({ preventScroll: true });
  }

  function paintNeeds(quiet) {
    var lines = data.needs.map(function (e) { return lineOf(e, true); });
    fold(N.needsFold, lines.length > 0, quiet);
    if (!lines.length) {
      // What was pressed has gone: the verdict says so, and holds the focus.
      if (N.needsFold.contains(document.activeElement)) N.title.focus({ preventScroll: true });
      return;
    }
    var more = lines.length > FEW + 1;
    rows(N.needs, more && !all ? lines.slice(0, FEW) : lines, quiet);
    N.more.hidden = !more;
    text(N.more.firstChild, all ? 'Show fewer' : 'Show ' + (lines.length - FEW) + ' more');
    write(N.more, 'aria-expanded', String(all));
  }

  /* How many things need an admin, on the tab. */
  function count() {
    var n = conn ? 0 : data.needs.length;
    var c = tab.querySelector('.space-tab__count');
    var is = n ? String(n) : '';
    if (c.textContent === is) return;
    c.textContent = is;
    write(tab, 'aria-label', 'Activity' + (n ? ', ' + n + (n === 1 ? ' needs you' : ' need you') : ''));
    c.classList.remove('is-pop');
    void c.offsetWidth;
    c.classList.toggle('is-pop', !!n);
  }

  /* ── Asking ── */

  /* A request with an end to it: one never answered is let go after *ms*, and fails as {hung: true}.
     Signed out, it fails here too, for the page to say so, rather than leave for the sign-in page. */
  function request(how, url, ms, body) {
    var stop = new AbortController();
    var hung = false;
    var limit = setTimeout(function () { hung = true; stop.abort(); }, ms);
    var opts = { stay: true, signal: stop.signal };
    return (how === 'get' ? MM.api.get(url, opts) : MM.api.post(url, body, opts)).then(function (got) {
      clearTimeout(limit);
      if (hung) throw { hung: true };
      return got;
    }, function (err) {
      clearTimeout(limit);
      throw hung ? { hung: true } : err;
    });
  }

  /* The words Settings has for a problem, loaded the first time there is one to say. */
  function wording(d) {
    var has = d.needs.concat(d.now).some(function (e) { return !e.title && e.problems; });
    if (!has || words) return Promise.resolve();
    if (MM.settings && MM.settings.downloadingWords) { words = MM.settings.downloadingWords; return Promise.resolve(); }
    return new Promise(function (resolve) {
      var s = el('script', '', null, { src: pane.getAttribute('data-words') });
      s.onload = function () { words = MM.settings.downloadingWords; resolve(); };
      s.onerror = function () { s.remove(); resolve(); }; // the server's own words stand in, and it is tried again
      document.head.append(s);
    });
  }

  function take(d) {
    var now = Date.now();
    if (data) stepMs = Math.max(EVERY, Math.min(2 * EVERY, now - cameAt));
    cameAt = now;
    // What the server has let go of is kept until it has slid off the left edge.
    var first = d.live.length ? d.live[0].at : d.point.at;
    live = live.filter(function (p) { return p.at < first && p.at >= d.at - 60 - 3 * EVERY / 1000; }).concat(d.live);
    if (!live.length || live[live.length - 1].at < d.point.at) live.push(d.point);
    var fresh = !tail.length || d.point.at - tail[tail.length - 1].at >= KEEP_S;
    if (fresh) tail = tail.filter(function (p) { return p.at > d.at - 3600; }).concat(d.point);
    var was = data ? ids(data) : null;
    data = d;
    fails = 0;
    conn = '';
    answered(d, now);
    // The header's dot and chip say the same as soon as they have asked.
    if (was !== null && was !== ids(d)) document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'activity' } }));
    count();
    return fresh;
  }

  /* A press is done with once its line has gone, or has stayed too long to believe it. */
  function answered(d, now) {
    var stands = {};
    d.needs.forEach(function (e) { stands[e.id] = e.button && e.button.act; });
    Object.keys(said).concat(Object.keys(busy)).forEach(function (id) {
      if (!stands[id]) { delete said[id]; delete busy[id]; return; }
      if (said[id] && said[id].until < now) delete said[id];
      if (!(busy[id] < now)) return;
      delete busy[id];
      saySo(id, PRESSES[stands[id]].still);
    });
  }

  /* On its own line, and to who cannot see it. */
  function saySo(id, sentence) {
    said[id] = { text: sentence, until: Date.now() + SAID_MS };
    byId('space-live').textContent = sentence;
  }

  function ids(d) { return d.needs.map(function (e) { return e.id; }).join(); }

  function ask() {
    clearTimeout(timer);
    if (!on || document.hidden || conn === 'out') return Promise.resolve();
    var mine = gen;
    return request('get', '/api/activity', HUNG_MS).then(function (d) {
      return wording(d).then(function () {
        if (mine !== gen) return;
        var fresh = take(d);
        paint(true);
        if (fresh) MEASURES.forEach(drawSpark);
        PERIODS.slice(1).forEach(function (p) {
          var h = past[p.id];
          if ((p === PERIODS[1] || (open && p === period)) && h && h.state === 'ok' && Date.now() - h.at > REREAD_MS) loadPast(p);
        });
      });
    }, function (err) {
      if (mine !== gen) return;
      fails += 1;
      if (err && err.status === 401) conn = 'out';
      else if (err && err.hung) conn = 'hung';
      else if (!data || fails >= LOST_AFTER) conn = 'lost';
      if (!conn) return;
      if (data) count();
      paint(false);
    }).catch(function (e) {
      console.error(e); // a line that can't be drawn does not end the asking
    }).then(function () {
      if (mine === gen && conn !== 'out') timer = setTimeout(MM.api.poll(ask), EVERY);
    });
  }

  /* Once, while another tab is on show: the count, and something to open Activity with. */
  function peek() {
    if (on) return;
    request('get', '/api/activity', HUNG_MS).then(function (d) {
      return wording(d).then(function () { if (!on) take(d); });
    }).catch(function () {}); // the tab says so itself once it is opened
  }

  function start() {
    if (on) return;
    on = true;
    gen++;
    letGo();
    fails = 0;
    conn = '';
    wasOk = null;
    if (data && Date.now() - cameAt > KNOWN_MS) {
      data = null;
      live = [];
    }
    paint(false, true);
    if (data) MEASURES.forEach(drawSpark);
    loadPast(PERIODS[1]);
    if (open) loadPast(period);
    ask();
  }

  function stop() {
    if (!on) return;
    on = false;
    gen++;
    spot = null;
    clearTimeout(timer);
  }

  document.addEventListener('visibilitychange', function () {
    letGo();
    if (!on) return;
    gen++; // an answer still on its way does not start a second round of asking
    clearTimeout(timer);
    if (document.hidden) return;
    loadPast(PERIODS[1]);
    if (open) loadPast(period);
    ask();
  });

  /* ── Presses ── */

  /* Try again and Resume, done from here. A line goes only once the server has seen the change. */
  function mend(id, act) {
    if (busy[id]) return;
    busy[id] = Infinity; // until it is answered
    delete said[id];
    paintNeeds(false);
    var sent = act === 'resume' ? request('post', '/api/engine/downloading/resume', PRESS_HUNG_MS)
      : request('post', '/api/engine/downloading/check', PRESS_HUNG_MS, { what: 'nzbget' });
    sent.then(function (got) {
      var still = act === 'retry' && (got.failed || [])[0];
      if (still) {
        var its = words ? words.problem(still, data.settings || {}) : {};
        delete busy[id];
        // It may answer now, and have something else against it.
        saySo(id, still.code === 'nzbget_down' ? PRESSES.retry.still : its.title || still.text || 'NZBGet needs a look.');
        paint(false);
        return;
      }
      busy[id] = Date.now() + DONE_MS;
      gen++;
      ask();
    }, function (err) {
      delete busy[id];
      if (err.status === 401) {
        gen++;
        conn = 'out';
        count();
        paint(false);
        return;
      }
      saySo(id, err.hung ? 'mediaman isn’t answering. Try again.' : MM.api.messageOf(err, 'That didn’t work. Try again.'));
      paint(false);
    });
  }

  function again() {
    if (conn === 'out') { window.location.assign(MM.api.loginUrl()); return; }
    if (trying) return;
    var held = N.again === document.activeElement;
    trying = true;
    paint(false);
    var seen = new Promise(function (resolve) { setTimeout(resolve, TRY_SEEN_MS); });
    gen++;
    ask().then(function () {
      if (!conn && held) N.title.focus({ preventScroll: true });
      return conn && seen;
    }).then(function () {
      trying = false;
      paint(false);
    });
  }

  // A touch is followed to its end by its own events: a scroll ends the pointer's while the finger is still down.
  pane.addEventListener('touchstart', press, { passive: true });
  pane.addEventListener('pointerdown', function (e) { if (e.pointerType !== 'touch') press(); });
  ['touchend', 'touchcancel'].forEach(function (type) {
    window.addEventListener(type, function (e) { if (!e.touches.length) lift(); }, true);
  });
  // WebKit ends the press of a link that is dragged without another word of it.
  window.addEventListener('dragend', lift, true);
  ['pointerup', 'pointercancel', 'pointermove'].forEach(function (type) {
    window.addEventListener(type, function (e) { if (e.pointerType !== 'touch' && !e.buttons) lift(); }, true);
  });

  pane.addEventListener('click', function (e) {
    var at = e.target.closest('a, button');
    if (!at || !pane.contains(at)) return;
    if (at.hasAttribute('data-measure')) { moves('mine', function () { toggle(at.getAttribute('data-measure')); }); return; }
    if (at.hasAttribute('data-period')) {
      choose(PERIODS.filter(function (p) { return p.id === at.getAttribute('data-period'); })[0]);
      return;
    }
    var does = at.getAttribute('data-press');
    if (does === 'more') moves('mine', function () { all = !all; paintNeeds(false); });
    else if (does === 'again') again();
    else if (does === 'past') { loadPast(period); paintOpen(false); }
    else if (does) mend(at.closest('.act-row')._id, does);
  });

  // The periods, by arrow key as any radio group.
  pane.addEventListener('keydown', function (e) {
    var by = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    var b = e.target.closest('[data-period]');
    if (!by || !b) return;
    e.preventDefault();
    choose(PERIODS[(PERIODS.indexOf(period) + by + PERIODS.length) % PERIODS.length]);
    b.parentNode.querySelector('[aria-checked="true"]').focus();
  });

  watch.activity = { shown: function (yes) { if (yes) start(); else stop(); }, peek: peek, refocus: function (node) { owed = node; } };

  // Opened at Activity by its address before this file ran.
  if (byId('space').classList.contains('is-open')) {
    if (tab.getAttribute('aria-selected') === 'true') start();
    else peek();
  }
})();
