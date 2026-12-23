/**
 * watch/languages.js — another language for a title, as views pushed inside the Audio & subtitles
 * chooser (watch/tracks.js): subtitles Plex finds and adds in seconds, or another copy of the
 * episode, its season or the film with the audio, which mediaman finds and downloads.
 *
 * MM.languages.create(ctx) is made by the chooser for a title; ctx gives its state and its way of
 * pushing, going back and going home. It gives the rows under each of the menu's columns, and is
 * told when the chooser opens and closes, so that copies on their way are followed only while it is
 * seen. Over a title's page its first view is pageView(): a few languages, each with its audio and
 * its subtitles, here or a press away, and any other found by its name.
 * MM.languages.line(tracks) says in one line what a title has.
 *
 *   GET  /api/watch/languages/<key>                the languages, the household's, copies asked for;
 *                                                  ?scope=season: what each episode of its season has
 *   GET  /api/watch/languages/<key>/subtitles      ?language: what Plex finds
 *   POST /api/watch/languages/<key>/subtitles      {language, index}: added, its track's id
 *   GET  /api/watch/languages/<key>/audio          ?language&scope: the copies found
 *   POST /api/watch/languages/<key>/audio          {language, scope, index}: downloaded
 */
(function (global) {
  'use strict';

  var MM = global.MM = global.MM || {};
  var FOLLOW_MS = 5000;      // how often a copy on its way is asked after, while it is seen
  var PICKED_MS = 170;

  var reduce = global.matchMedia ? global.matchMedia('(prefers-reduced-motion: reduce)') : null;
  function ms(n) { return reduce && reduce.matches ? Math.min(n, 150) : n; }
  function phone() { return !!(global.matchMedia && global.matchMedia('(max-width: 699.98px)').matches); }

  /* A track with no language code goes by the name the player gives it, where that is a language:
     not mediaman's own "Track 2", nor Plex's "Unknown", and without Plex's "(AAC Stereo)". */
  function trackLang(t) {
    if (t.language) return MM.tracks.langWords(t.language);
    var label = String(t.label || '').replace(/\s*\(.*\)$/, '');
    return t.language_name || (/^(track \d+|unknown)$/i.test(label) ? '' : label);
  }

  function fold(s) { return String(s).normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase(); }
  function andList(xs) { return xs.length < 2 ? xs.join('') : xs.slice(0, -1).join(', ') + ' and ' + xs[xs.length - 1]; }
  /* A list short enough for a line: the first two and a count, past three. */
  function some(xs) { return andList(xs.length > 3 ? xs.slice(0, 2).concat((xs.length - 2) + ' more') : xs); }

  /* "English and French · subtitles in 6 languages": the line under a title's button. */
  function line(state) {
    function names(list, skip) {
      var out = [];
      (list || []).forEach(function (t) { var n = !t[skip] && trackLang(t); if (n && out.indexOf(n) < 0) out.push(n); });
      return out;
    }
    var audio = names(state.audio_tracks, 'commentary');
    var subs = names(state.subtitle_tracks, 'forced');
    var many = audio.length > 3;
    var heard = many ? 'Audio in ' + audio.length + ' languages' : andList(audio) || 'Audio language not marked';
    return heard + ' · ' + (!subs.length ? 'no subtitles' : 'subtitles in ' + (subs.length === 1 ? subs[0] : subs.length + (many ? '' : ' languages')));
  }

  var el = global.MM.dom.el;
  function span(cls, text) { return el('span', cls, text); }
  function button(cls, text) { var b = el('button', cls, text); b.type = 'button'; return b; }
  function icon(name, cls) { return MM.dom.icon(name, cls); }

  /* The middle of a view, which scrolls where the glass is too short for it. */
  function scroller(v) {
    var body = el('div', 'lp-scroll');
    body.addEventListener('scroll', function () { MM.tracks.fadeEnds(body); });
    v.appendChild(body);
    return body;
  }

  /* Scrolls *within* so that *what* is in sight, and nothing around it. */
  function reveal(what, within) {
    if (!what.getBoundingClientRect || !within.getBoundingClientRect) return;
    var r = what.getBoundingClientRect();
    var s = within.getBoundingClientRect();
    if (r.bottom > s.bottom) within.scrollTop += Math.min(r.bottom - s.bottom, r.top - s.top);
    else if (r.top < s.top) within.scrollTop -= s.top - r.top;
  }

  /* The title's page, and all that shows its downloads, reads again how it stands. */
  function copyAsked() { document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'copy' } })); }

  function qualityOf(copy) { return copy.quality ? MM.dom.quality(copy.quality) : ''; }

  function sizeText(bytes) {
    if (!bytes) return '';
    if (bytes >= 1e9) return (bytes / 1e9).toFixed(bytes >= 1e10 ? 0 : 1) + ' GB';
    return Math.max(1, Math.round(bytes / 1e6)) + ' MB';
  }
  function ageText(days) {
    if (days == null) return '';
    if (days < 1) return 'new today';
    if (days < 60) return days + (days === 1 ? ' day old' : ' days old');
    if (days < 730) return Math.round(days / 30) + ' months old';
    return Math.round(days / 365) + ' years old';
  }

  /* Up and down within a list of options. */
  function arrows(list) {
    list.addEventListener('keydown', function (e) {
      var all = Array.prototype.slice.call(list.querySelectorAll('[role="option"]')).filter(function (x) { return !x.disabled; });
      var at = all.indexOf(document.activeElement);
      if (at < 0) return;
      var to = null;
      if (e.key === 'ArrowDown') to = Math.min(at + 1, all.length - 1);
      else if (e.key === 'ArrowUp') to = Math.max(at - 1, 0);
      else if (e.key === 'Home') to = 0;
      else if (e.key === 'End') to = all.length - 1;
      if (to == null) return;
      e.preventDefault();
      all.forEach(function (x) { x.setAttribute('tabindex', '-1'); });
      all[to].setAttribute('tabindex', '0');
      all[to].focus();
    });
  }

  function create(ctx) {
    var key = ctx.key;
    var base = '/api/watch/languages/' + encodeURIComponent(key);
    var info = null;           // what GET <base> said
    var asking = null;
    var follow = null;
    var BY = {};

    function st() { return ctx.state() || {}; }
    function episode() { return !!st().series; }
    function thing() { return episode() ? 'episode' : 'film'; }
    function seasonName() { return info && info.season != null ? 'Season ' + info.season : 'the season'; }

    function own(code) {
      return (BY[code] && BY[code].native) || (MM.tracks.nameIn(code, code)) || code;
    }
    function en(code) { return (BY[code] && BY[code].name) || MM.tracks.langWords(code) || code; }
    function all() { return (info && info.languages) || []; }

    function ask() {
      if (asking) return asking;
      // A season's episodes are read once, not as a copy is followed.
      asking = MM.api.get(base + (st().wholeSeason && !(info && info.episodes) ? '?scope=season' : '')).then(function (data) {
        asking = null;
        if (!data.episodes && info) { data.episodes = info.episodes; data.unread = info.unread; }
        take(data);
        return info;
      }, function (err) {
        asking = null;
        throw err;
      });
      return asking;
    }

    /* Each answer is drawn into what is shown, in place: the focus and the scroll stay where they
       are while a copy comes. */
    function take(data) {
      var were = copies();
      info = data;
      BY = {};
      all().forEach(function (l) { BY[l.code] = l; });
      placeRows();
      tick();
      keepFollowing();
      /* One gone from the list with its language now in the file has come in. */
      var came = were.filter(function (c) { return !again(c) && !copyOf(c.id) && inFile(c.language); });
      came.forEach(function (c) { landed[c.language] = true; });
      if (came.length) {
        ctx.changed();
        if (info.episodes) { info.episodes = null; ask().catch(function () {}); }
      }
      if (paint) paint();
    }

    function copies() { return (info && info.copies) || []; }
    function copyOf(id) { return copies().filter(function (c) { return c.id === id; })[0] || null; }
    /* One that will not come as it is: looked for again from its row. */
    function again(c) { return c.status === 'lacks' || c.status === 'failed'; }
    function onTheWay() { return copies().filter(function (c) { return !again(c); }); }

    /* The menu's rows of copies, one a copy, in the order given: a new one put in under the audio
       tracks, one gone taken out, the focus it had passed to the row after it. */
    function placeRows() {
      var get = MM.dom.qa('[data-lp-get]')[0];
      if (!get || !get.parentNode) return;
      var col = get.parentNode;
      var ids = copies().map(function (c) { return String(c.id); });
      MM.dom.qa('.lp-pending[data-copy]', col).forEach(function (r) {
        if (ids.indexOf(r.getAttribute('data-copy')) >= 0) return;
        if (r === document.activeElement) {
          var next = r.nextSibling;
          while (next && next.classList.contains('lp-pending') && ids.indexOf(next.getAttribute('data-copy')) < 0) next = next.nextSibling;
          (next && next.classList.contains('lp-pending') ? next : get).focus({ preventScroll: true });
        }
        r.remove();
      });
      /* A row already where it belongs is not moved: moving it would take the focus off it. */
      var anchor = col.querySelector('.player-av-loud') || get;
      copies().slice().reverse().forEach(function (c) {
        var r = col.querySelector('.lp-pending[data-copy="' + c.id + '"]') || pendingRow(c);
        if (r.nextSibling !== anchor) col.insertBefore(r, anchor);
        anchor = r;
      });
      ctx.fit();
    }

    function keepFollowing() {
      clearTimeout(follow);
      follow = null;
      if (!ctx.isOpen() || !onTheWay().length) return;
      follow = setTimeout(function () { ask().catch(function () { keepFollowing(); }); }, FOLLOW_MS);
    }

    /* How each copy is getting on, wherever it is drawn: its row in the menu, its card. */
    function tick() {
      copies().forEach(function (c) {
        MM.dom.qa('[data-copy="' + c.id + '"]').forEach(function (n) {
          n.style.setProperty('--p', c.progress == null ? 0 : c.progress);
          MM.dom.qa('.lp-line', n).forEach(function (line) { writeLine(line, c); });
          if (n.classList.contains('lp-pending')) fillRow(n, c);
        });
      });
    }

    function showsPct(c) { return c.status === 'downloading' && c.progress != null; }

    /* The words of a copy's line: how it is, how far, how long it has left. */
    function writeLine(line, c) {
      line.querySelector('.lp-state').textContent = statusText(c) + (showsPct(c) ? ' · ' : '');
      var pct = line.querySelector('.lp-pct');
      pct.textContent = showsPct(c) ? c.progress + '%' : '';
      pct.hidden = !showsPct(c);
      line.querySelector('.lp-left').textContent = leftText(c);
    }

    function lineOf(cls, pctTag) {
      var line = span(cls + ' lp-line');
      line.appendChild(span('lp-state'));
      var pct = el(pctTag || 'span', 'lp-pct');
      pct.hidden = true;
      line.appendChild(pct);
      line.appendChild(span('lp-left'));
      return line;
    }

    function leftText(c) {
      if (c.status !== 'downloading' || c.minutes_left == null) return '';
      var m = c.minutes_left;
      if (m < 1) return ' · <1m left';
      return ' · about ' + window.MM.dom.minutes(m) + ' left';
    }

    function statusText(c) {
      if (c.status === 'downloading') return 'On its way';
      if (c.status === 'importing') return 'Almost in · being put in place';
      if (c.status === 'stuck') return 'Stuck · mediaman won’t put it in place';
      if (c.status === 'waiting_for_space') return 'Waiting for space';
      if (c.status === 'making_room') return 'Making room';
      if (c.status === 'failed') return 'Didn’t download · look for another';
      if (c.status === 'lacks') return 'Came without it · look again';
      return 'Asked for · waiting to start';
    }

    function spoken(c) {
      if (c.status === 'lacks') return en(c.language) + ' audio: the new copy came without it. Look for another.';
      if (c.status === 'failed') return en(c.language) + ' audio: the new copy didn’t download. Look for another.';
      return en(c.language) + ' audio, ' + statusText(c).replace(' · ', ', ') + (showsPct(c) ? ', ' + c.progress + ' percent' : '') + '. Show progress.';
    }

    /* ── The menu's rows ── */

    function more(main, sub, iconName, onClick) {
      var b = button('lp-more');
      var dot = span('lp-more-dot');
      dot.appendChild(icon(iconName));
      b.appendChild(dot);
      var words = span('player-av-text');
      words.appendChild(span('player-av-main', main));
      words.appendChild(span('player-av-sub', sub));
      b.appendChild(words);
      b.appendChild(icon('i-chevron-right', 'lp-more-go'));
      b.addEventListener('click', function (e) { e.stopPropagation(); onClick(); });
      return b;
    }

    function pendingRow(c) {
      var b = button('lp-pending');
      var id = c.id;
      b.setAttribute('data-copy', id);
      var words = span('player-av-text');
      words.appendChild(span('player-av-main', own(c.language)));
      var line = lineOf('player-av-sub lp-pending-line');
      words.appendChild(line);
      var bar = span('lp-pending-bar');
      bar.appendChild(el('i'));
      words.appendChild(bar);
      b.appendChild(words);
      b.style.setProperty('--p', c.progress == null ? 0 : c.progress);
      writeLine(line, c);
      fillRow(b, c);
      /* What the copy is when it is pressed, not when the row was made. */
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        var now = copyOf(id) || c;
        if (again(now)) ctx.push(audioView(now.language, now.scope === 'season' ? 'season' : episode() ? 'episode' : 'movie'));
        else ctx.push(onwayView(now));
      });
      return b;
    }

    /* The row's look by how the copy is: one to look for again, or one stuck, says so in amber. */
    function fillRow(b, c) {
      b.classList.toggle('lp-pending--lacks', again(c));
      b.classList.toggle('lp-pending--stuck', c.status === 'stuck');
      var bar = b.querySelector('.lp-pending-bar');
      bar.hidden = again(c);
      bar.classList.toggle('is-waiting', c.progress == null && c.status !== 'stuck');
      var want = again(c) ? 'i-chevron-right' : 'i-arrow-down';
      var ico = b.querySelector('.lp-pending-ico');
      if (!ico || ico.getAttribute('data-ico') !== want) {
        var next = icon(want, 'lp-pending-ico');
        next.setAttribute('data-ico', want);
        b.insertBefore(next, ico);
        if (ico) ico.remove();
      }
      b.setAttribute('aria-label', spoken(c));
    }

    /* The copies on their way, then *between* (the loud switch), then the row to get another: the
       order placeRows keeps. */
    function audioRows(between) {
      var rows = copies().map(pendingRow).concat(between || []);
      var get = more('Get another language…', 'A new copy · can take hours', 'i-plus', function () { ctx.push(langsView('audio')); });
      get.setAttribute('data-lp-get', '');
      rows.push(get);
      return rows;
    }

    function subtitleRows() {
      return [more('Add subtitles…', 'Any language · in seconds', 'i-plus', function () { ctx.push(langsView('subs')); })];
    }

    /* ── A view's head: back, what it is, and on a phone or over a page, Close ── */

    function head(title, backLabel, noBack) {
      var h = el('div', 'lp-head');
      if (!noBack) {
        var b = button('lp-back');
        b.setAttribute('aria-label', backLabel || 'Back');
        b.setAttribute('title', backLabel || 'Back');
        b.appendChild(icon('i-chevron-left'));
        b.addEventListener('click', function (e) { e.stopPropagation(); ctx.back(); });
        h.appendChild(b);
      }
      h.appendChild(el('h2', 'lp-title', title));
      var x = button('player-av-close lp-x');
      x.setAttribute('aria-label', 'Close');
      x.appendChild(icon('i-xmark'));
      x.addEventListener('click', function (e) { e.stopPropagation(); ctx.close(true); });
      h.appendChild(x);
      return h;
    }

    function status() {
      var s = el('p', 'sr-only');
      s.setAttribute('role', 'status');
      return s;
    }

    function emptyBox(ic, title, line, acts, cls) {
      var b = el('div', 'lp-empty' + (cls ? ' ' + cls : ''));
      var dot = span('lp-empty-dot');
      dot.appendChild(icon(ic));
      b.appendChild(dot);
      b.appendChild(el('p', 'lp-empty-title', title));
      b.appendChild(el('p', 'lp-empty-line', line));
      if (acts && acts.length) {
        var a = el('div', 'lp-acts');
        acts.forEach(function (x, i) {
          var p = button('player-pill lp-act' + (x[2] ? ' player-pill--primary' : ''), x[0]);
          if (i === 0) p.setAttribute('data-first', '');
          p.addEventListener('click', function (e) { e.stopPropagation(); x[1](); });
          a.appendChild(p);
        });
        b.appendChild(a);
      }
      return b;
    }

    function searchField(label, controls) {
      var field = el('label', 'lp-search');
      field.appendChild(icon('i-magnifying-glass'));
      var input = el('input', 'lp-input');
      input.type = 'search';
      input.setAttribute('aria-label', label);
      input.setAttribute('autocomplete', 'off');
      input.setAttribute('spellcheck', 'false');
      input.setAttribute('aria-controls', controls);
      field.appendChild(input);
      var clear = button('lp-clear');
      clear.setAttribute('aria-label', 'Clear the search');
      clear.appendChild(icon('i-xmark'));
      clear.hidden = true;
      field.appendChild(clear);
      return { field: field, input: input, clear: clear };
    }

    /* ── The languages, for subtitles and for audio ── */

    function onTitle(mode, code) {
      var s = st();
      var list = mode === 'subs'
        ? (s.subtitle_tracks || []).filter(function (t) { return !t.forced; })
        : (s.audio_tracks || []).filter(function (t) { return !t.commentary; });
      return list.filter(function (t) { return t.language === code; })[0] || null;
    }

    function langsView(mode, opts) {
      opts = opts || {};
      var v = el('div', 'lp-langs-view');
      var subs = mode === 'subs';
      v.appendChild(head(subs ? 'Add subtitles' : 'Get another language', 'Back'));
      v.appendChild(el('p', 'lp-lede', subs
        ? 'Plex searches OpenSubtitles. They’re added to this ' + thing() + ' in a few seconds.'
        : 'Audio can’t be added to a file. mediaman looks for another copy of this ' + thing() + ' that has it.'));
      var search = searchField('Search languages', 'lp-list-' + mode);
      var input = search.input;
      var clear = search.clear;
      v.appendChild(search.field);
      var list = el('div', 'lp-list');
      list.id = 'lp-list-' + mode;
      list.setAttribute('role', 'listbox');
      list.setAttribute('aria-label', subs ? 'Subtitle languages' : 'Audio languages');
      list.addEventListener('scroll', function () { MM.tracks.fadeEnds(list); });
      v.appendChild(list);
      var count = status();
      v.appendChild(count);

      var top = [];
      var groups = [];
      var chosen = opts.chosen;  // ticked only once the person picks one
      var mineDefault = null;

      /* Who comes first. Subtitles: English, then what this person picked, then the household's.
         Audio: the household's languages, then what the title has, which only switches. */
      function order() {
        var taken = {};
        var known = function (c) { return !!BY[c]; };
        function take(codes) { return (codes || []).filter(function (c) { if (taken[c] || !known(c)) return false; taken[c] = true; return true; }); }
        top = [];
        groups = [];
        if (subs) {
          top = take(['en']);
          mineDefault = info && info.subtitle_default;
          var recent = take(info && info.recent);
          if (recent.length) groups.push(['Recent', recent]);
          var common = take(info && info.household_subtitles);
          if (common.length) groups.push(['Common in this household', common]);
        } else {
          var want = take(['en'].concat((info && info.household_audio) || []).filter(function (c) { return !onTitle('audio', c); }));
          if (want.length) groups.push(['For this household', want]);
          var have = take((st().audio_tracks || []).filter(function (t) { return !t.commentary; }).map(function (t) { return t.language; }));
          if (have.length) groups.push(['On this ' + thing(), have]);
        }
      }

      function mark(into, text, q) {
        var at = q ? fold(text).indexOf(q) : -1;
        if (at < 0) { into.textContent = text; return; }
        into.appendChild(document.createTextNode(text.slice(0, at)));
        into.appendChild(el('mark', 'lp-hit', text.slice(at, at + q.length)));
        into.appendChild(document.createTextNode(text.slice(at + q.length)));
      }

      function option(code, q) {
        var o = button('player-av-row lp-opt');
        o.setAttribute('role', 'option');
        o.setAttribute('aria-selected', String(code === chosen));
        o.setAttribute('tabindex', '-1');
        o.setAttribute('data-code', code);
        o.setAttribute('lang', code);
        var words = span('player-av-text');
        var main = span('player-av-main');
        mark(main, own(code), q);
        words.appendChild(main);
        if (en(code) !== own(code)) {
          var sub = span('player-av-sub');
          sub.setAttribute('lang', 'en');
          mark(sub, en(code), q);
          words.appendChild(sub);
        }
        o.appendChild(words);
        var has = onTitle(mode, code);
        if (subs && code === mineDefault && !q) o.appendChild(span('player-av-tag', 'Your default'));
        if (has) o.appendChild(span('player-av-tag lp-here', !subs && has.id === st().audio ? 'Playing' : 'On this title'));
        o.appendChild(icon('i-check', 'player-menu-tick'));
        return o;
      }

      function groupTitle(t) { var p = el('p', 'player-menu-title lp-group', t); p.setAttribute('role', 'presentation'); return p; }

      function draw(q) {
        list.textContent = '';
        clear.hidden = !q;
        input.placeholder = info ? 'Search ' + all().length + ' languages' : 'Search languages';
        if (!info) {
          list.setAttribute('aria-busy', 'true');
          for (var i = 0; i < 6; i++) list.appendChild(skelRow());
          return;
        }
        list.removeAttribute('aria-busy');
        var sorted = all().slice().sort(function (a, b) { return a.native.localeCompare(b.native, 'en', { sensitivity: 'base' }); });
        if (!q) {
          top.forEach(function (c) { list.appendChild(option(c)); });
          groups.forEach(function (g) {
            list.appendChild(groupTitle(g[0]));
            g[1].forEach(function (c) { list.appendChild(option(c)); });
          });
          list.appendChild(groupTitle('All languages'));
          sorted.forEach(function (l) { list.appendChild(option(l.code)); });
          count.textContent = '';
        } else {
          var hits = sorted.filter(function (l) { return fold(l.native).indexOf(q) >= 0 || fold(l.name).indexOf(q) >= 0 || l.code === q; });
          if (!hits.length) {
            var none = el('div', 'lp-nomatch');
            none.appendChild(el('p', 'lp-nomatch-title', 'No language called “' + input.value.trim() + '”'));
            none.appendChild(el('p', 'lp-nomatch-line', (subs ? 'Plex searches ' : 'There are ') + all().length + ' languages. Try its English name, like “Greek”, or its own, like “Ελληνικά”.'));
            list.appendChild(none);
            count.textContent = 'No languages match.';
          } else {
            hits.forEach(function (l) { list.appendChild(option(l.code, q)); });
            count.textContent = hits.length + (hits.length === 1 ? ' language matches.' : ' languages match.');
          }
        }
        var opts2 = list.querySelectorAll('.lp-opt');
        var sel = list.querySelector('.lp-opt[aria-selected="true"]') || opts2[0];
        if (sel) sel.setAttribute('tabindex', '0');
        list.scrollTop = 0;
        requestAnimationFrame(function () { MM.tracks.fadeEnds(list); });
      }

      function pick(o) {
        if (ctx.busy()) return;
        var code = o.getAttribute('data-code');
        chosen = code;
        list.querySelectorAll('.lp-opt').forEach(function (x) { x.setAttribute('aria-selected', String(x === o)); });
        o.classList.add('is-picked');
        ctx.busy(true);
        setTimeout(function () {
          ctx.busy(false);
          var has = onTitle(mode, code);
          if (has) {
            ctx.switchTo(subs ? { subtitle: has.id } : { audio: has.id });
            return;
          }
          if (subs) ctx.push(subResultsView(code));
          else ctx.push(audioView(code, !episode() ? 'movie' : st().wholeSeason ? 'season' : 'episode'));
        }, ms(PICKED_MS));
      }

      input.addEventListener('input', function () { draw(fold(input.value.trim())); });
      clear.addEventListener('click', function (e) { e.stopPropagation(); input.value = ''; draw(''); input.focus(); });
      list.addEventListener('click', function (e) { var o = e.target.closest('.lp-opt'); if (o) { e.stopPropagation(); pick(o); } });
      list.addEventListener('keydown', function (e) {
        var o = e.target.closest && e.target.closest('.lp-opt');
        if (!o) return;
        var opts3 = Array.prototype.slice.call(list.querySelectorAll('.lp-opt'));
        var at = opts3.indexOf(o);
        var to = null;
        if (e.key === 'ArrowDown') to = Math.min(at + 1, opts3.length - 1);
        else if (e.key === 'ArrowUp') { if (at === 0) { e.preventDefault(); input.focus(); return; } to = at - 1; }
        else if (e.key === 'Home') to = 0;
        else if (e.key === 'End') to = opts3.length - 1;
        else if (e.key === 'PageDown') to = Math.min(at + 8, opts3.length - 1);
        else if (e.key === 'PageUp') to = Math.max(at - 8, 0);
        else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(o); return; }
        if (to == null) return;
        e.preventDefault();
        opts3.forEach(function (x) { x.setAttribute('tabindex', '-1'); });
        opts3[to].setAttribute('tabindex', '0');
        opts3[to].focus();
        if (opts3[to].scrollIntoView) opts3[to].scrollIntoView({ block: 'nearest' });
      });
      input.addEventListener('keydown', function (e) {
        var first = list.querySelector('.lp-opt');
        if (e.key === 'ArrowDown' && first) { e.preventDefault(); (list.querySelector('.lp-opt[tabindex="0"]') || first).focus(); }
        else if (e.key === 'Enter') { e.preventDefault(); var only = list.querySelector('.lp-opt[tabindex="0"]') || first; if (only) pick(only); }
        else if (e.key === 'Escape' && input.value) { e.preventDefault(); e.stopPropagation(); input.value = ''; draw(''); }
      });
      /* Typing anywhere in the view goes to the search. */
      v.addEventListener('keydown', function (e) {
        if (e.target === input || e.ctrlKey || e.metaKey || e.altKey) return;
        if ((e.key.length === 1 && e.key !== ' ') || (e.key === 'Backspace' && input.value)) input.focus();
      });
      if (opts.q) input.value = opts.q;
      function fill() {
        order();
        draw(fold((opts.q || input.value || '').trim()));
      }
      fill();
      /* Each failure, the first or after Try again, leaves the way to try again. */
      /* Try again goes with its button: the keyboard waits on the search (on a phone, the list, so
         no keyboard springs up) and goes to the chosen language once they come. */
      function load(retried) {
        ask().then(function () {
          ctx.settle(function () {
            fill();
            if (retried && phone()) (list.querySelector('.lp-opt[tabindex="0"]') || input).focus();
          });
        }, function () {
          list.textContent = '';
          list.removeAttribute('aria-busy');
          list.appendChild(emptyBox('i-triangle-exclamation', 'The languages didn’t load', 'Plex or mediaman didn’t answer. Try again in a moment.',
            [['Try again', function () {
              if (phone()) { list.setAttribute('tabindex', '-1'); list.focus(); } else input.focus();
              draw('');
              load(true);
            }, true]], 'lp-empty--error'));
          if (retried) list.querySelector('.lp-act').focus();
        });
      }
      if (!info) load(false);
      /* On a laptop the search takes the keyboard; on a phone the chosen language does, so no
         keyboard springs up over the list. */
      (phone() && !opts.q ? (list.querySelector('.lp-opt[tabindex="0"]') || input) : input).setAttribute('data-first', '');
      return {
        el: v, deep: true, label: subs ? 'Add subtitles' : 'Get another language',
        remake: function () { return langsView(mode, { chosen: chosen }); },
        after: function () { requestAnimationFrame(function () { MM.tracks.fadeEnds(list); }); },
      };
    }

    function skelRow() {
      var s = el('div', 'lp-skel-row');
      s.appendChild(span('skel skel--line lp-skel-a'));
      s.appendChild(span('skel skel--line lp-skel-b'));
      return s;
    }

    /* ── Subtitles Plex found ── */

    function kindOf(r) {
      if (r.forced) return 'Signs & songs only';
      if (r.hearing_impaired) return 'SDH · sounds described too';
      return 'Full subtitles';
    }

    function subResultsView(code) {
      var v = el('div', 'lp-results-view');
      var alive = true;
      v.appendChild(head(en(code) + ' subtitles', 'Back to languages'));
      var lede = el('p', 'lp-lede');
      v.appendChild(lede);
      var list = el('div', 'lp-list lp-results');
      list.setAttribute('role', 'listbox');
      list.setAttribute('aria-label', en(code) + ' subtitles found');
      list.addEventListener('scroll', function () { MM.tracks.fadeEnds(list); });
      v.appendChild(list);
      var said = status();
      v.appendChild(said);

      function loading() {
        v.classList.remove('lp-short');
        lede.textContent = 'Searching OpenSubtitles…';
        list.textContent = '';
        list.hidden = false;
        list.setAttribute('aria-busy', 'true');
        for (var i = 0; i < 3; i++) list.appendChild(skelRow());
        MM.dom.qa('.lp-empty', v).forEach(function (n) { n.remove(); });
      }
      function search() {
        loading();
        MM.api.get(base + '/subtitles?language=' + encodeURIComponent(code)).then(function (data) {
          if (alive) ctx.settle(function () { results(data.found || []); });
        }, function (err) {
          if (alive) ctx.settle(function () { failed(err); });
        });
      }
      function results(found) {
        list.textContent = '';
        list.removeAttribute('aria-busy');
        if (!found.length) { empty(); return; }
        lede.textContent = found.length + ' found on OpenSubtitles · best match first';
        said.textContent = found.length + ' ' + en(code) + ' subtitles found.';
        found.forEach(function (r, i) {
          var o = button('player-av-row lp-opt lp-res');
          o.setAttribute('role', 'option');
          o.setAttribute('aria-selected', 'false');
          o.setAttribute('tabindex', i === 0 ? '0' : '-1');
          if (i === 0) o.setAttribute('data-first', '');
          var words = span('player-av-text');
          words.appendChild(span('player-av-main', kindOf(r)));
          var sub = span('player-av-sub lp-file', r.file);
          sub.title = r.file;
          words.appendChild(sub);
          o.appendChild(words);
          if (i === 0) o.appendChild(span('player-av-tag lp-best', 'Best match'));
          var add = span('lp-add');
          add.appendChild(span('lp-add-word', 'Add'));
          o.appendChild(add);
          o.addEventListener('click', function (e) { e.stopPropagation(); adding(o, r, i); });
          list.appendChild(o);
        });
        MM.dom.placed(list);
        arrows(list);
        requestAnimationFrame(function () { MM.tracks.fadeEnds(list); });
        if (ctx.byKeys() && document.activeElement && document.activeElement.classList && document.activeElement.classList.contains('player-av')) list.querySelector('[data-first]').focus({ preventScroll: true });
      }
      function empty() {
        lede.textContent = '';
        list.hidden = true;
        v.classList.add('lp-short');
        v.appendChild(emptyBox('i-captions', 'No ' + en(code) + ' subtitles for this ' + thing() + ' yet',
          'OpenSubtitles has none. People add them often, so look again in a few days.',
          [['Pick another language', function () { ctx.back(); }, true]]));
        said.textContent = 'No ' + en(code) + ' subtitles found.';
      }
      function failed(err) {
        lede.textContent = '';
        list.textContent = '';
        list.hidden = true;
        v.classList.add('lp-short');
        var busy = err && err.status === 429;
        var e = emptyBox('i-triangle-exclamation', busy ? 'Too many searches just now' : 'Couldn’t search for ' + en(code) + ' subtitles',
          busy ? MM.api.messageOf(err, 'Wait a minute, then look again.') : 'Plex didn’t manage the search this time. Nothing was added; try again in a moment.',
          [['Try again', search, true], ['Back', function () { ctx.back(); }]], 'lp-empty--error');
        e.setAttribute('role', 'alert');
        v.appendChild(e);
      }
      function adding(o, r, index) {
        if (ctx.busy() || list.classList.contains('is-adding')) return;
        list.classList.add('is-adding');
        o.classList.add('is-adding');
        o.setAttribute('aria-selected', 'true');
        list.querySelectorAll('.lp-res').forEach(function (x) { if (x !== o) x.disabled = true; });
        var add = o.querySelector('.lp-add');
        add.textContent = '';
        add.appendChild(span('player-btn-ring lp-ring'));
        add.appendChild(span('lp-add-word', 'Adding…'));
        lede.textContent = 'Adding to Plex. It takes a few seconds.';
        said.textContent = 'Adding ' + en(code) + ' subtitles. It takes a few seconds.';
        MM.api.post(base + '/subtitles', { language: code, index: index }).then(function (data) {
          if (!alive) return;
          if (!data.subtitle) {
            done();
            lede.textContent = 'Plex is still adding them. They’ll be in the menu next time it opens.';
            said.textContent = lede.textContent;
            return;
          }
          ctx.added({
            id: String(data.subtitle), language: code, label: en(code), language_name: en(code),
            forced: !!r.forced, hearing_impaired: !!r.hearing_impaired,
          });
        }, function (err) {
          if (!alive) return;
          done();
          lede.textContent = err && err.error === 'search_again'
            ? 'That search is too old. Go back and pick the language again.'
            : err && err.status === 429
              ? 'Subtitles you asked for are still being added. Try again once they’re in.'
              : 'Couldn’t add them: Plex didn’t answer. Try again.';
          said.textContent = lede.textContent;
        });
        function done() {
          list.classList.remove('is-adding');
          o.classList.remove('is-adding');
          o.setAttribute('aria-selected', 'false');
          list.querySelectorAll('.lp-res').forEach(function (x) { x.disabled = false; });
          add.textContent = '';
          add.appendChild(span('lp-add-word', 'Add'));
        }
      }
      search();
      return {
        el: v, label: en(code) + ' subtitles',
        gone: function () { alive = false; },
      };
    }

    /* ── Another copy, with that audio ── */

    function chip(code, cls) {
      var c = span('lp-chip' + (cls ? ' ' + cls : ''), own(code));
      c.setAttribute('lang', code);
      return c;
    }
    function chips(codes, want) {
      var row = span('lp-chips');
      codes.forEach(function (c) { row.appendChild(chip(c, c === want ? 'lp-chip--want' : '')); });
      return row;
    }
    function shortName(code) { return en(code).replace(/ \(.*\)$/, ''); }

    function copyLine(have) {
      var p = el('div', 'lp-have');
      p.appendChild(span('lp-have-label', 'You have'));
      p.appendChild(chips(have.languages || []));
      var meta = [qualityOf(have), sizeText(have.size_bytes)].filter(Boolean).join(' · ');
      if (meta) p.appendChild(span('lp-have-meta', meta));
      return p;
    }

    var WAITS = 'Waits for room on the disk first';
    /* Said of a copy that is only taken as a person picks it. */
    function onlyPicked(ver) { return 'mediaman doesn’t take it by itself: ' + ver.why; }

    function copyCard(ver, want, i, found, still) {
      var have = found.have || {};
      var c = button('lp-ver');
      if (still) { c.disabled = true; c.classList.add('is-still'); c.setAttribute('role', 'presentation'); }
      else {
        c.setAttribute('role', 'option');
        c.setAttribute('aria-selected', 'false');
        c.setAttribute('tabindex', i === 0 ? '0' : '-1');
        if (i === 0) c.setAttribute('data-first', '');
      }
      var top = span('lp-ver-top');
      top.appendChild(chips(ver.languages, want));
      if (i === 0 && !still && !ver.why) top.appendChild(span('player-av-tag lp-best', 'Best match'));
      c.appendChild(top);
      var meta = [ver.season_pack ? seasonName() : '', qualityOf(ver), sizeText(ver.size_bytes), ageText(ver.age_days), ver.indexer].filter(Boolean).join(' · ');
      c.appendChild(span('lp-ver-meta', meta));
      var line = span('lp-ver-line');
      line.appendChild(document.createTextNode(ver.season_pack ? 'Replaces the season’s episodes once it’s ready' : 'Replaces the copy you have once it’s ready'));
      var gone = loss(ver, found, ' audio goes');
      if (gone) {
        line.appendChild(document.createTextNode(' · '));
        line.appendChild(span('lp-lose', gone));
      } else if ((have.languages || []).length) {
        line.appendChild(document.createTextNode(' · keeps ' + andList(have.languages.map(shortName))));
      }
      c.appendChild(line);
      if (ver.waits && !still) c.appendChild(span('lp-ver-line', WAITS));
      if (ver.why && !still) c.appendChild(span('lp-ver-line', onlyPicked(ver)));
      if (!still) c.appendChild(icon('i-chevron-right', 'lp-ver-go'));
      return c;
    }

    function seg(scope, onPick) {
      var s = el('div', 'lp-seg');
      s.setAttribute('role', 'radiogroup');
      s.setAttribute('aria-label', 'What to look for');
      var thumb = span('lp-seg-thumb');
      thumb.setAttribute('aria-hidden', 'true');
      s.appendChild(thumb);
      [['episode', 'This episode'], ['season', 'Whole season']].forEach(function (p) {
        var b = button('lp-seg-btn', p[1]);
        b.setAttribute('role', 'radio');
        b.setAttribute('data-scope', p[0]);
        b.addEventListener('click', function (e) { e.stopPropagation(); onPick(p[0]); });
        s.appendChild(b);
      });
      s.addEventListener('keydown', function (e) {
        if (!/^Arrow(Left|Right)$/.test(e.key)) return;
        e.preventDefault();
        var other = s.querySelector('[aria-checked="false"]');
        if (other) other.click();
      });
      function mark(to) {
        s.classList.toggle('is-second', to === 'season');
        s.querySelectorAll('.lp-seg-btn').forEach(function (b) {
          var on = b.getAttribute('data-scope') === to;
          b.setAttribute('aria-checked', String(on));
          b.setAttribute('tabindex', on ? '0' : '-1');
        });
      }
      mark(scope);
      s.mark = mark;
      return s;
    }

    function audioView(code, scope) {
      var v = el('div', 'lp-audio-view');
      var alive = true;
      var round = 0;
      var found = null;
      v.appendChild(head(shortName(code) + ' audio', 'Back to languages'));
      var segEl = null;
      if (scope !== 'movie') {
        segEl = seg(scope, function (to) {
          if (to === scope) return;
          scope = to;
          segEl.mark(to);
          var b = segEl.querySelector('[aria-checked="true"]');
          if (b) b.focus();
          ctx.settle(search);
        });
        v.appendChild(segEl);
        // It swells round the choice under the pointer or the keyboard's (core/swell.js).
        if (window.MM.swell) window.MM.swell.attach(segEl, { items: function () { return segEl.querySelectorAll('.lp-seg-btn'); } });
      }
      var haveSlot = el('div', 'lp-have-slot');
      v.appendChild(haveSlot);
      if (info && info.have) haveSlot.appendChild(copyLine(info.have));
      var body = el('div', 'lp-audio-body');
      v.appendChild(body);
      var said = status();
      v.appendChild(said);

      function what() { return scope === 'season' ? seasonName() : scope === 'episode' ? 'this episode' : 'this film'; }

      function search() {
        var mine = ++round;
        v.classList.remove('lp-short');
        body.textContent = '';
        var line = el('p', 'lp-looking');
        line.appendChild(span('player-btn-ring lp-ring'));
        line.appendChild(document.createTextNode('Looking for copies of ' + what() + ' with ' + shortName(code) + ' audio…'));
        body.appendChild(line);
        for (var i = 0; i < 3; i++) {
          var s = el('div', 'lp-skel-ver');
          s.appendChild(span('skel skel--line lp-skel-c'));
          s.appendChild(span('skel skel--line lp-skel-a'));
          s.appendChild(span('skel skel--line lp-skel-b'));
          body.appendChild(s);
        }
        said.textContent = 'Looking for copies with ' + shortName(code) + ' audio.';
        MM.api.get(base + '/audio?language=' + encodeURIComponent(code) + '&scope=' + scope).then(function (data) {
          if (!alive || mine !== round) return;
          found = data;
          haveSlot.textContent = '';
          haveSlot.appendChild(copyLine(data.have || {}));
          ctx.settle(results);
        }, function (err) {
          if (!alive || mine !== round) return;
          ctx.settle(function () { failed(err); });
        });
      }

      function results() {
        var copies = found.found || [];
        body.textContent = '';
        if (!copies.length) { nothing(); return; }
        var list = el('div', 'lp-list lp-vers');
        list.setAttribute('role', 'listbox');
        list.setAttribute('aria-label', 'Copies with ' + shortName(code) + ' audio');
        list.addEventListener('scroll', function () { MM.tracks.fadeEnds(list); });
        copies.forEach(function (ver, i) {
          var c = copyCard(ver, code, i, found);
          c.addEventListener('click', function (e) { e.stopPropagation(); ctx.push(confirmView(code, scope, ver, i, found)); });
          list.appendChild(c);
        });
        body.appendChild(el('p', 'lp-found', copies.length + (copies.length === 1 ? ' copy' : ' copies') + ' found · best match first'));
        body.appendChild(list);
        said.textContent = copies.length + (copies.length === 1 ? ' copy' : ' copies') + ' with ' + shortName(code) + ' audio found.';
        arrows(list);
        requestAnimationFrame(function () { MM.tracks.fadeEnds(list); });
      }

      function nothing() {
        v.classList.add('lp-short');
        var acts = [];
        if (scope === 'episode') acts.push(['Look at the whole season', function () { segEl.querySelector('[data-scope="season"]').click(); }]);
        body.appendChild(emptyBox('i-magnifying-glass', 'No ' + shortName(code) + ' audio for ' + what(),
          scope === 'movie'
            ? 'No release of this film that mediaman would take has ' + shortName(code) + ' audio.'
            : 'No release of ' + what() + ' that mediaman would take has ' + shortName(code) + ' audio. mediaman can’t make a dub.', acts));
        said.textContent = 'No copies with ' + shortName(code) + ' audio.';
        if (code.length === 2) offerSubtitles();
      }

      /* Where no copy has the audio, subtitles in the language may. */
      function offerSubtitles() {
        MM.api.get(base + '/subtitles?language=' + encodeURIComponent(code)).then(function (data) {
          var n = (data.found || []).length;
          if (!alive || !n || !v.classList.contains('lp-short')) return;
          var f = el('div', 'lp-fallback');
          var dot = span('lp-more-dot');
          dot.appendChild(icon('i-captions'));
          f.appendChild(dot);
          var words = span('lp-fallback-text');
          words.appendChild(el('span', 'lp-fallback-title', own(code) + ' subtitles are there now'));
          words.appendChild(el('span', 'lp-fallback-line', n + ' on OpenSubtitles · added in a few seconds'));
          f.appendChild(words);
          var b = button('player-pill player-pill--primary lp-act', 'Add subtitles');
          b.setAttribute('aria-label', 'Add ' + en(code) + ' subtitles');
          b.addEventListener('click', function (e) { e.stopPropagation(); ctx.push(subResultsView(code)); });
          f.appendChild(b);
          ctx.settle(function () { body.appendChild(f); });
          said.textContent = 'No copies with ' + shortName(code) + ' audio. ' + en(code) + ' subtitles can be added instead.';
        }, function () { /* the audio's answer stands alone */ });
      }

      function failed(err) {
        v.classList.add('lp-short');
        body.textContent = '';
        body.appendChild(searchFailed(err, search));
      }

      search();
      return {
        el: v, label: shortName(code) + ' audio',
        gone: function () { alive = false; },
      };
    }

    /* Why the search for a copy failed, with the way to try it again. */
    function searchFailed(err, retry) {
      var title = 'mediaman didn’t answer';
      var words = 'Nothing was asked for and nothing changed. It may be busy; try again in a moment.';
      // The server's own words, where it gives them, say what went wrong in its terms.
      var told = err && err.status !== 429 && err.data && err.data.message;
      if (told) { title = 'Can’t look for a copy'; words = told; }
      else if (err && err.status === 429) { title = 'Too many searches just now'; words = MM.api.messageOf(err, 'Each one asks every indexer. Wait a minute, then look again.'); }
      var e = emptyBox('i-triangle-exclamation', title, words,
        [['Try again', function () { ctx.settle(retry); }, true], ['Back', function () { ctx.back(); }]], 'lp-empty--error');
      e.setAttribute('role', 'alert');
      return e;
    }

    /* Why a copy was not asked for. */
    function refusedWords(err, code) {
      return err && err.status === 429
        ? 'Too many downloads asked for just now. Try again in a minute.'
        : err && err.error === 'search_again'
          ? 'That search is too old. Go back and look again.'
          : err && err.error === 'already_asked'
            ? 'A copy with ' + shortName(code) + ' audio is already on its way for this ' + thing() + '.'
            : MM.api.messageOf(err, 'mediaman didn’t take it. Nothing was asked for; try again in a moment.');
    }

    function confirmView(code, scope, ver, index, found) {
      var v = el('div', 'lp-confirm-view');
      var alive = true;
      v.appendChild(head('Get ' + shortName(code) + ' audio?', 'Back to the copies'));
      /* What it says scrolls, and the answer stays at the foot of the glass however short it is. */
      var body = scroller(v);
      body.appendChild(copyCard(ver, code, 0, found, true));
      var ul = el('ul', 'lp-facts');
      function li(ic, text, cls) { var x = el('li', cls || ''); x.appendChild(icon(ic)); x.appendChild(span('', text)); ul.appendChild(x); }
      li('i-download', 'Downloads ' + (sizeText(ver.size_bytes) || 'it') + (ver.indexer ? ' from ' + ver.indexer : '') + '. That takes minutes to hours.');
      if (ver.waits) li('i-clock', 'There’s no room for it yet. It downloads by itself once there is' + (ver.evicts ? ', and older titles may be removed to make room.' : '.'));
      if (ver.why) li('i-triangle-exclamation', onlyPicked(ver) + '.', 'lp-warn');
      li('i-play', 'What you have keeps playing until the new copy is in. Then it takes its place, for everyone here.');
      var gone = loss(ver, found, ' audio goes');
      if (gone) li('i-triangle-exclamation', gone + ' with the old copy. mediaman keeps one copy of each ' + thing() + '.', 'lp-warn');
      body.appendChild(ul);
      var note = el('p', 'lp-confirm-note');
      note.setAttribute('role', 'alert');
      note.hidden = true;
      body.appendChild(note);
      var acts = el('div', 'lp-acts lp-acts--end');
      var no = button('player-pill lp-act', 'Back');
      no.addEventListener('click', function (e) { e.stopPropagation(); ctx.back(); });
      var yes = button('player-pill player-pill--primary lp-act', ver.season_pack ? 'Get the season' : 'Get this copy');
      yes.setAttribute('data-first', '');
      yes.addEventListener('click', function (e) {
        e.stopPropagation();
        if (yes.disabled) return;
        yes.disabled = no.disabled = true;
        yes.textContent = 'Asking…';
        MM.api.post(base + '/audio', { language: code, scope: scope, index: index }).then(function (data) {
          copyAsked();
          if (!alive) return;
          take(Object.assign({}, info || {}, { copies: data.copies || [] }));
          var mine = (data.copies || []).filter(function (c) { return c.language === code; })[0];
          if (mine) ctx.ahead(onwayView(mine));
          else ctx.home();
        }, function (err) {
          if (!alive) return;
          yes.disabled = no.disabled = false;
          yes.textContent = ver.season_pack ? 'Get the season' : 'Get this copy';
          note.hidden = false;
          requestAnimationFrame(function () { reveal(note, body); });
          note.textContent = refusedWords(err, code);
        });
      });
      acts.appendChild(no);
      acts.appendChild(yes);
      v.appendChild(acts);
      return { el: v, label: 'Get ' + shortName(code) + ' audio?', gone: function () { alive = false; }, after: function () { MM.tracks.fadeEnds(body); } };
    }

    function onwayView(c) {
      var s = st();
      var v = el('div', 'lp-onway-view');
      v.appendChild(head(shortName(c.language) + ' audio', 'Back to Audio & subtitles'));
      var body = scroller(v);
      var dw = el('div', 'dw lp-dw');
      dw.setAttribute('data-copy', c.id);
      dw.style.setProperty('--p', c.progress || 0);
      var a = el('div', 'dw__link');
      if (s.art) {
        var art = el('img', 'dw__art');
        art.setAttribute('data-broken-on-error', '');
        art.src = s.art;
        art.alt = '';
        var fill = el('img', 'dw__fill');
        fill.setAttribute('data-broken-on-error', '');
        fill.src = s.art;
        fill.alt = '';
        a.appendChild(art);
        a.appendChild(fill);
      }
      var text = span('dw__text');
      text.appendChild(span('dw__title', s.title + (c.scope === 'season' ? ' · ' + seasonName() : '')));
      var line = lineOf('dw__line', 'strong');
      writeLine(line, c);
      text.appendChild(line);
      text.appendChild(span('dw__fix', 'With ' + andList((c.release_languages || []).map(shortName)) + ' audio' + (c.quality ? ' · ' + c.quality : '')));
      a.appendChild(text);
      var bar = span('dw__bar');
      bar.appendChild(el('i'));
      a.appendChild(bar);
      dw.appendChild(a);
      body.appendChild(dw);
      var ul = el('ul', 'lp-facts');
      function li(ic, t) { var x = el('li'); x.appendChild(icon(ic)); x.appendChild(span('', t)); ul.appendChild(x); }
      li('i-play', 'Keep watching. This copy plays until the new one is in.');
      li('i-download', 'You’ll find it in Downloads too, and here under Audio until it’s done.');
      body.appendChild(ul);
      var acts = el('div', 'lp-acts lp-acts--end');
      var done = button('player-pill player-pill--primary lp-act', 'Done');
      done.setAttribute('data-first', '');
      done.addEventListener('click', function (e) { e.stopPropagation(); ctx.home(); });
      acts.appendChild(done);
      v.appendChild(acts);
      return { el: v, label: shortName(c.language) + ' audio, on its way', after: function () { MM.tracks.fadeEnds(body); } };
    }

    /* ── Over a title's page: a few languages, here or a press away ── */

    var subsAsked = {};  // by language: subtitles asked for since the chooser was made
    var landed = {};     // languages whose copy came in while it was there
    var paint = null;    // draws the page's list of languages again
    var led = {};        // by view: the press that led deeper from it, which has the focus on the way out

    /* The keys of the season's episodes that have *code*, by what was read of them. */
    function having(kind, code) {
      var list = kind === 'subs' ? 'subtitles' : 'audio';
      return ((info && info.episodes) || []).filter(function (e) { return e[list].indexOf(code) >= 0; }).map(function (e) { return e.key; });
    }

    function inFile(code) { return ((info && info.have && info.have.languages) || []).indexOf(code) >= 0; }

    /* Of a season, whether every episode has it. */
    function here(kind, code) {
      if (kind === 'subs' && (subsAsked[code] || {}).state === 'added') return true;
      if (st().wholeSeason) return having(kind, code).length === st().wholeSeason.keys.length;
      return !!onTitle(kind, code) || (kind === 'audio' && inFile(code));
    }

    /* How many of the season's episodes were not read: what those have is not known. */
    function unread() {
      var read = ((info && info.episodes) || []).map(function (e) { return e.key; });
      return st().wholeSeason.keys.filter(function (k) { return read.indexOf(k) < 0; }).length;
    }

    /* What only some episodes of a season are known to have, "Audio on 3 of 8 episodes"; else nothing. */
    function partly(code) {
      if (!st().wholeSeason) return '';
      var all = st().wholeSeason.keys.length;
      var read = all - unread();
      var said = [['audio', 'Audio'], ['subs', 'Subtitles']].map(function (p) {
        var n = having(p[0], code).length;
        return n && n < all ? p[1] + ' on ' + n : '';
      }).filter(Boolean);
      return said.length ? said.join(', ').replace(', S', ', s') + ' of ' + (read < all ? 'the ' + read + ' episodes read' : all + ' episodes') : '';
    }

    /* What the copy *ver* takes away, *how* it is said: of a season, in how many of its episodes. */
    function loss(ver, found, how) {
      var gone = ver.loses || [];
      var whole = gone.filter(function (c) { return !found.files || ver.loses_in[c] === found.files; });
      var said = whole.length ? [some(whole.map(shortName)) + how] : [];
      gone.forEach(function (c) {
        if (whole.indexOf(c) < 0) said.push(shortName(c) + how + ' in ' + ver.loses_in[c] + ' of ' + found.files + ' episodes');
      });
      if (found.unread) said.push('what ' + (found.files ? found.unread + ' more ' : 'its ') + (found.unread === 1 ? 'episode has' : 'episodes have') + ' could not be read');
      var text = said.join(', ');
      return text && text.charAt(0).toUpperCase() + text.slice(1);
    }
    function copyFor(code) { return copies().filter(function (c) { return c.language === code; })[0] || null; }

    function unique(codes) {
      return codes.filter(function (c, i) { return c && codes.indexOf(c) === i; });
    }

    /* Three: the household's two commonest, then this person's own. Past them, whatever something
       was asked for. */
    function rowCodes() {
      var audio = info.household_audio || [];
      var subs = info.household_subtitles || [];
      var house = [];
      for (var i = 0; i < Math.max(audio.length, subs.length); i++) house.push(audio[i], subs[i]);
      var listed = function (c) { return BY[c]; };
      house = unique(house.filter(listed));
      var few = unique(house.slice(0, 2).concat(info.subtitle_default, info.recent || [], house, 'en').filter(listed)).slice(0, 3);
      return unique(few.concat(copies().map(function (c) { return c.language; }), Object.keys(subsAsked), Object.keys(landed)));
    }

    function sayOf(code) {
      var s = subsAsked[code];
      if (s && s.state === 'find') return 'Looking for subtitles…' + (s.of ? ' ' + s.at + ' of ' + s.of : '');
      if (s && s.why) return s.why;
      if (s && s.state === 'added') return 'Subtitles added. Pick them in the player.';
      if (s && s.state === 'pending') return 'Plex is still adding them. They’ll be in the menu next time it opens.';
      if (s && s.state === 'none') return 'No subtitles found right now';
      var c = copyFor(code);
      var name = shortName(code);
      if (!c) return landed[code] ? 'The copy with ' + name + ' audio is in' : partly(code);
      if (c.status === 'downloading') {
        return showsPct(c) ? 'Copy with ' + name + ' audio: ' + c.progress + '%' + leftText(c).replace(' · ', ', ') : 'Copy with ' + name + ' audio is on its way';
      }
      if (c.status === 'waiting') return 'The copy you asked for is up next';
      if (c.status === 'importing') return 'Swapping it in';
      return statusText(c);
    }

    var PARTS = [['audio', 'Audio', 'audio'], ['subs', 'Subtitles', 'subtitles']];

    function paintPart(b, part, code) {
      var copy = copyFor(code);
      var s = subsAsked[code];
      var is = here(part[0], code) ? 'here'
        : (part[0] === 'audio' ? copy && !again(copy) : s && (s.state === 'find' || s.state === 'pending')) ? 'wait' : 'get';
      if (b.getAttribute('data-is') !== is) {
        b.setAttribute('data-is', is);
        b.textContent = '';
        if (is === 'wait') b.appendChild(span('player-btn-ring lp-ring'));
        else b.appendChild(icon(is === 'here' ? 'i-check' : 'i-plus'));
        b.appendChild(span('', part[1]));
      }
      var named = shortName(code);
      b.setAttribute('aria-label', is === 'get' ? 'Get ' + part[2] + ' in ' + named : part[1] + ' in ' + named + (is === 'here' ? ': here' : ': on the way'));
      if (is === 'get') b.removeAttribute('aria-disabled');
      else b.setAttribute('aria-disabled', 'true');
      /* What cannot be pressed is passed over by Tab, but for the one the keyboard is on. */
      b.setAttribute('tabindex', is === 'get' || b === document.activeElement ? '0' : '-1');
    }

    function langRow(code, from) {
      var row = el('div', 'lp-row');
      row.setAttribute('data-lang', code);
      var text = span('lp-row-text');
      text.appendChild(span('lp-row-name', shortName(code)));
      var said = span('lp-row-say');
      said.appendChild(span('lp-row-words'));
      var link = button('lp-link', 'Not right?');
      link.setAttribute('aria-label', 'Not right? Other ' + shortName(code) + ' subtitles');
      link.addEventListener('click', function (e) {
        e.stopPropagation();
        led[from] = { code: code, part: 'subs' };
        ctx.push(pickView(code));
      });
      said.appendChild(link);
      text.appendChild(said);
      row.appendChild(text);
      var acts = span('lp-row-acts');
      PARTS.forEach(function (part) {
        var b = button('lp-got');
        b.setAttribute('data-part', part[0]);
        b.addEventListener('click', function (e) {
          e.stopPropagation();
          if (b.getAttribute('data-is') !== 'get') return;
          if (part[0] === 'subs') { getSubs(code); return; }
          led[from] = { code: code, part: 'audio' };
          ctx.push(offerView(code, !episode() ? 'movie' : st().wholeSeason ? 'season' : 'episode'));
        });
        acts.appendChild(b);
      });
      row.appendChild(acts);
      return row;
    }

    /* The rows of *codes*, in order, ahead of *tail*: those that stay are the same nodes, so that
       the focus stays on its button. What a row newly says is read out by *said*. */
    function paintRows(box, codes, tail, from, said) {
      var rows = {};
      MM.dom.qa('.lp-row', box).forEach(function (r) { rows[r.getAttribute('data-lang')] = r; });
      codes.forEach(function (code, i) {
        var row = rows[code] || langRow(code, from);
        var fresh = !rows[code];
        delete rows[code];
        if (box.children[i] !== row) box.insertBefore(row, box.children[i] || tail);
        row.querySelectorAll('.lp-got').forEach(function (b, n) { paintPart(b, PARTS[n], code); });
        var words = row.querySelector('.lp-row-words');
        var say = sayOf(code);
        if (words.textContent !== say) {
          words.textContent = say;
          if (!fresh && say) said.textContent = shortName(code) + ': ' + say;
        }
        var s = subsAsked[code];
        row.querySelector('.lp-link').hidden = !(s && s.state === 'added' && s.found.length > 1);
        row.querySelector('.lp-row-say').hidden = !say;
      });
      Object.keys(rows).forEach(function (code) { rows[code].remove(); });
    }

    /* The press that led deeper takes the keyboard again. */
    function returnTo(box, from) {
      var at = led[from];
      delete led[from];
      if (!at) return false;
      var b = at.other ? box.querySelector('.lp-other')
        : box.querySelector('.lp-row[data-lang="' + at.code + '"] .lp-got[data-part="' + at.part + '"]');
      if (!b) return false;
      b.setAttribute('data-first', '');
      b.setAttribute('tabindex', '0');
      return true;
    }

    /* The languages, asked for where they are not known, with the way to ask again. */
    function whenKnown(box, draw) {
      if (info) return;
      for (var i = 0; i < 3; i++) box.appendChild(skelRow());
      ask().then(function () { ctx.settle(draw); }, function () {
        box.textContent = '';
        box.appendChild(emptyBox('i-triangle-exclamation', 'The languages didn’t load', 'Plex or mediaman didn’t answer. Try again in a moment.',
          [['Try again', function () { box.textContent = ''; whenKnown(box, draw); }, true]], 'lp-empty--error'));
      });
    }

    function pageView() {
      var v = el('div', 'lp-page-view');
      v.appendChild(head('Languages and subtitles', 'Close', true));
      var body = scroller(v);
      var said = status();
      v.appendChild(said);
      var group = el('div', 'lp-card');
      var other = button('lp-other');
      var words = span('lp-row-text');
      words.appendChild(span('lp-row-name', 'Another language'));
      var rest = span('lp-row-say');
      words.appendChild(rest);
      other.appendChild(words);
      other.appendChild(icon('i-chevron-right', 'lp-more-go'));
      other.addEventListener('click', function (e) {
        e.stopPropagation();
        led.page = { other: true };
        ctx.push(findView(''));
      });
      group.appendChild(other);

      function draw() {
        if (!info) return;
        if (!group.parentNode) {
          body.textContent = '';
          body.appendChild(group);
          var season = st().wholeSeason;
          var lost = season ? unread() : 0;
          body.appendChild(el('p', 'lp-note', 'What you add is there for everyone' + (season ? ', on every episode of ' + season.name : '') + '.' +
            (!lost ? '' : lost === season.keys.length ? ' What its episodes have could not be read.'
              : ' What ' + lost + ' of its ' + season.keys.length + ' episodes ' + (lost === 1 ? 'has' : 'have') + ' could not be read.')));
        }
        var codes = rowCodes();
        paintRows(group, codes, other, 'page', said);
        var theirs = (st().audio_tracks || []).filter(function (t) { return !t.commentary; })
          .concat((st().subtitle_tracks || []).filter(function (t) { return !t.forced; }))
          .map(function (t) { return t.language; });
        // Of a season, what any of its episodes has.
        if (st().wholeSeason) theirs = [].concat.apply([], (info.episodes || []).map(function (e) { return e.audio.concat(e.subtitles); }));
        theirs = theirs
          .filter(function (c, i, list) { return c && list.indexOf(c) === i && codes.indexOf(c) < 0; })
          .map(shortName);
        rest.textContent = theirs.length ? some(theirs) + (theirs.length > 1 ? ' are' : ' is') + ' here too' : '';
        rest.hidden = !theirs.length;
        MM.tracks.fadeEnds(body);
      }

      paint = draw;
      draw();
      whenKnown(body, draw);
      if (!returnTo(group, 'page')) (group.querySelector('.lp-got[data-is="get"]') || other).setAttribute('data-first', '');
      return { el: v, label: 'Languages and subtitles', sub: true, remake: pageView, after: function () { MM.tracks.fadeEnds(body); } };
    }

    /* Any other language, found by its first letters: never the whole list. */
    function findView(typed) {
      var v = el('div', 'lp-find-view');
      v.appendChild(head('Another language', 'Back to languages'));
      var search = searchField('Which language?', 'lp-hits');
      var input = search.input;
      input.placeholder = 'Which language?';
      input.setAttribute('enterkeyhint', 'search');
      input.value = typed;
      v.appendChild(search.field);
      var body = scroller(v);
      body.id = 'lp-hits';
      var said = status();
      v.appendChild(said);
      var group = el('div', 'lp-card');
      var none = el('p', 'lp-note');

      function hits(q) {
        var starts = [];
        var holds = [];
        all().slice().sort(function (a, b) { return a.name.localeCompare(b.name, 'en'); }).forEach(function (l) {
          var names = [fold(l.name), fold(l.native)];
          if (l.code === q || names.some(function (n) { return n.indexOf(q) === 0; })) starts.push(l.code);
          else if (names.some(function (n) { return n.indexOf(q) > 0; })) holds.push(l.code);
        });
        return starts.concat(holds).slice(0, 4);
      }

      function draw() {
        typed = input.value;
        search.clear.hidden = !typed;
        if (!info) return;
        var q = fold(typed.trim());
        var found = q ? hits(q) : [];
        if (!group.parentNode) {
          body.textContent = '';
          body.appendChild(group);
          body.appendChild(none);
        }
        group.hidden = !found.length;
        paintRows(group, found, null, 'find', said);
        none.hidden = !!found.length;
        var words = q ? 'No language called “' + typed.trim() + '”. Check the spelling.' : 'Type the first letters.';
        if (none.textContent !== words) none.textContent = words;
        MM.tracks.fadeEnds(body);
      }

      input.addEventListener('input', draw);
      search.clear.addEventListener('click', function (e) { e.stopPropagation(); input.value = ''; draw(); input.focus(); });
      input.addEventListener('keydown', function (e) {
        var first = group.querySelector('.lp-got[data-is="get"]');
        if ((e.key === 'ArrowDown' || e.key === 'Enter') && first) { e.preventDefault(); first.focus(); }
        else if (e.key === 'Escape' && input.value) { e.preventDefault(); e.stopPropagation(); input.value = ''; draw(); }
      });
      paint = draw;
      draw();
      whenKnown(body, draw);
      if (!returnTo(group, 'find')) input.setAttribute('data-first', '');
      return { el: v, label: 'Another language', remake: function () { return findView(typed); } };
    }

    /* ── Subtitles from the page: the best match is added at the press ── */

    function redraw() { if (paint) ctx.settle(paint); }

    function subsFailed(err) {
      if (err && err.error === 'adding_already') return 'Subtitles you asked for are still being added. Try again once they’re in.';
      if (err && err.status === 429) return MM.api.messageOf(err, 'Too many searches just now. Wait a minute, then try again.');
      return 'Couldn’t add them: Plex didn’t answer. Try again.';
    }

    function findSubs(code) {
      return MM.api.get(base + '/subtitles?language=' + encodeURIComponent(code)).then(function (data) { return data.found || []; });
    }

    /* The best match for each episode of the season, one after another. An episode that has them, by
       what was read or by its own answer, is passed over, and what a refusal stopped goes on from there at the next press. */
    function getSeasonSubs(code) {
      var keys = st().wholeSeason.keys;
      var has = (subsAsked[code] || {}).has || {};
      having('subs', code).forEach(function (k) { has[k] = true; });
      var asked = subsAsked[code] = { state: 'find', found: [], at: 0, of: keys.length, has: has };
      function count() { return keys.filter(function (k) { return has[k]; }).length; }
      function one(k) {
        var of = '/api/watch/languages/' + encodeURIComponent(k) + '/subtitles';
        return MM.api.get(of + '?language=' + encodeURIComponent(code)).then(function (data) {
          if (data.has) return true;
          return (data.found || []).length ? MM.api.post(of, { language: code, index: 0 }).then(function () { return true; }) : false;
        }).then(function (is) { if (is) has[k] = true; });
      }
      function next(i) {
        if (i === keys.length) return null;
        asked.at = i + 1;
        redraw();
        return (has[keys[i]] ? Promise.resolve() : one(keys[i])).then(function () { return next(i + 1); });
      }
      Promise.resolve().then(function () { return next(0); }).then(function () {
        var n = count();
        asked.state = n === keys.length ? 'added' : 'none';
        asked.why = n === keys.length ? 'Subtitles are on every episode.'
          : n ? 'Subtitles are on ' + n + ' of ' + keys.length + ' episodes. None found for the rest right now.' : '';
      }, function (err) {
        var n = count();
        asked.state = 'bad';
        asked.why = (n ? 'Subtitles are on ' + n + ' of ' + keys.length + ' episodes. ' : '') + subsFailed(err);
      }).then(function () {
        if (has[key]) ctx.changed();
        redraw();
      });
    }

    function addSubs(code, asked, index) {
      return MM.api.post(base + '/subtitles', { language: code, index: index }).then(function (data) {
        asked.at = index;
        asked.state = data.subtitle ? 'added' : 'pending';
        if (data.subtitle) ctx.changed();
      });
    }

    function getSubs(code) {
      if (st().wholeSeason) { getSeasonSubs(code); return; }
      var asked = subsAsked[code] = { state: 'find', found: [], at: 0 };
      redraw();
      findSubs(code).then(function (found) {
        asked.found = found;
        if (!found.length) { asked.state = 'none'; return null; }
        return addSubs(code, asked, 0);
      }).then(redraw, function (err) {
        asked.state = 'bad';
        asked.why = subsFailed(err);
        redraw();
      });
    }

    /* "Not right?": the others found, one of which takes a press. */
    function pickView(code) {
      var v = el('div', 'lp-pick-view');
      var alive = true;
      var asked = subsAsked[code];
      v.appendChild(head(shortName(code) + ' subtitles', 'Back to languages'));
      var body = scroller(v);
      var list = el('div', 'lp-card');
      list.setAttribute('role', 'listbox');
      list.setAttribute('aria-label', shortName(code) + ' subtitles found');
      body.appendChild(list);
      body.appendChild(el('p', 'lp-note', 'Drifting out of step, or not what you wanted? Pick another and try it.'));
      var note = el('p', 'lp-confirm-note');
      note.setAttribute('role', 'alert');
      note.hidden = true;
      body.appendChild(note);

      function draw() {
        list.textContent = '';
        asked.found.forEach(function (r, i) {
          var o = button('player-av-row lp-opt');
          o.setAttribute('role', 'option');
          o.setAttribute('aria-selected', String(i === asked.at));
          o.setAttribute('tabindex', i === Math.max(asked.at, 0) ? '0' : '-1');
          if (i === Math.max(asked.at, 0)) o.setAttribute('data-first', '');
          var words = span('player-av-text');
          words.appendChild(span('player-av-main', i === 0 ? 'Best match' : kindOf(r)));
          var sub = span('player-av-sub lp-file', [i === 0 && kindOf(r) !== 'Full subtitles' ? kindOf(r) : '', r.provider, r.file].filter(Boolean).join(' · '));
          sub.title = r.file;
          words.appendChild(sub);
          o.appendChild(words);
          o.appendChild(icon('i-check', 'player-menu-tick'));
          o.addEventListener('click', function (e) { e.stopPropagation(); pick(o, i); });
          list.appendChild(o);
        });
      }

      function say(text) {
        note.hidden = false;
        note.textContent = text;
      }

      function pick(o, index) {
        if (ctx.busy()) return;
        if (index === asked.at) { ctx.back(); return; }
        ctx.busy(true);
        o.setAttribute('aria-busy', 'true');
        note.hidden = true;
        addSubs(code, asked, index).then(function () {
          ctx.busy(false);
          if (alive) ctx.back();
        }, function (err) {
          ctx.busy(false);
          o.removeAttribute('aria-busy');
          if (!alive) return;
          if (!err || err.error !== 'search_again') { say(subsFailed(err)); return; }
          /* What was found is gone by now: looked for again, to be picked from. */
          findSubs(code).then(function (found) {
            asked.found = found;
            asked.at = -1;
            if (!alive) return;
            draw();
            say('That search was too old, so it looked again. Pick one.');
          }, function (again) { if (alive) say(subsFailed(again)); });
        });
      }

      draw();
      arrows(list);
      return { el: v, label: shortName(code) + ' subtitles', gone: function () { alive = false; }, after: function () { MM.tracks.fadeEnds(body); } };
    }

    /* ── A copy with that audio, from the page: the best one offered, the rest a press away ── */

    function agoText(days) {
      if (days == null) return '';
      return days < 1 ? 'today' : ageText(days).replace(' old', ' ago');
    }

    function offerView(code, scope) {
      var v = el('div', 'lp-offer-view');
      var alive = true;
      var round = 0;
      var name = shortName(code);
      v.appendChild(head(name + ' audio', 'Back to languages'));
      var segEl = null;
      if (scope !== 'movie' && !st().wholeSeason) {
        segEl = seg(scope, function (to) {
          if (to === scope) return;
          scope = to;
          segEl.mark(to);
          var on = segEl.querySelector('[aria-checked="true"]');
          if (on) on.focus();
          ctx.settle(search);
        });
        v.appendChild(segEl);
      }
      var body = scroller(v);
      var said = status();
      v.appendChild(said);

      function what() { return scope === 'season' ? seasonName() : scope === 'episode' ? 'this episode' : 'this film'; }

      function search() {
        var mine = ++round;
        body.textContent = '';
        var looking = el('p', 'lp-looking');
        looking.appendChild(span('player-btn-ring lp-ring'));
        looking.appendChild(document.createTextNode('Looking for a copy with ' + name + ' audio…'));
        body.appendChild(looking);
        said.textContent = looking.textContent;
        MM.api.get(base + '/audio?language=' + encodeURIComponent(code) + '&scope=' + scope).then(function (data) {
          if (alive && mine === round) ctx.settle(function () { results(data.found || [], data); });
        }, function (err) {
          if (!alive || mine !== round) return;
          ctx.settle(function () { body.textContent = ''; body.appendChild(searchFailed(err, search)); });
        });
      }

      function results(found, data) {
        body.textContent = '';
        if (!found.length) { nothing(); return; }
        var at = 0;
        var card = el('div', 'lp-offer');
        var line = el('p', 'lp-offer-top');
        var quality = span('');
        var size = span('lp-offer-size');
        line.appendChild(quality);
        line.appendChild(size);
        var facts = el('p', 'lp-offer-facts');
        card.appendChild(line);
        card.appendChild(facts);
        var effect = el('p', 'lp-note');
        var takes = document.createTextNode('');
        var lost = el('b');
        effect.appendChild(takes);
        effect.appendChild(lost);
        var yes = button('btn btn--primary lp-act lp-wide');
        var note = el('p', 'lp-confirm-note');
        note.setAttribute('role', 'alert');
        note.hidden = true;

        function spokenLanguages(ver) { return some((ver.languages || []).map(shortName)); }
        function yesWords() { return found[at].season_pack ? 'Get the season' : 'Get this copy'; }
        function show() {
          var ver = found[at];
          quality.textContent = qualityOf(ver) || 'Another copy';
          size.textContent = sizeText(ver.size_bytes);
          var ago = agoText(ver.age_days);
          facts.textContent = 'Audio in ' + spokenLanguages(ver) + '.' + (ago ? ' Added ' + ago + '.' : '') +
            (ver.season_pack ? ' It holds all of ' + seasonName() + '.' : '');
          takes.textContent = (ver.why ? onlyPicked(ver) + '. ' : '') + (ver.waits ? WAITS + (ver.evicts ? ', and older titles may be removed to make it. ' : '. ') : '') + 'It takes the place of ' + (scope === 'season' ? 'the season’s episodes' : 'the one here') + ', for everyone, once it’s in. ';
          var gone = loss(ver, data, ' audio will be lost');
          lost.textContent = gone && gone + '.';
          lost.hidden = !gone;
          yes.textContent = yesWords();
        }

        yes.addEventListener('click', function (e) {
          e.stopPropagation();
          if (yes.disabled) return;
          yes.disabled = true;
          yes.textContent = 'Asking…';
          note.hidden = true;
          MM.api.post(base + '/audio', { language: code, scope: scope, index: at }).then(function (data) {
            copyAsked();
            take(Object.assign({}, info || {}, { copies: data.copies || [] }));
            if (alive) ctx.back();
          }, function (err) {
            if (!alive) return;
            yes.disabled = false;
            yes.textContent = yesWords();
            note.hidden = false;
            note.textContent = refusedWords(err, code);
            requestAnimationFrame(function () { reveal(note, body); });
          });
        });

        body.appendChild(card);
        body.appendChild(effect);
        body.appendChild(yes);
        MM.dom.placed(yes);
        body.appendChild(note);
        show();
        said.textContent = 'Found ' + quality.textContent + ', ' + size.textContent + '. ' + effect.textContent;
        if (found.length > 1) body.appendChild(others());
        MM.tracks.fadeEnds(body);

        function others() {
          var box = el('div', 'lp-others');
          var rest = found.length - 1;
          var more = button('lp-show lp-act', 'Show ' + rest + (rest === 1 ? ' other copy' : ' other copies'));
          more.addEventListener('click', function (e) {
            e.stopPropagation();
            var list = el('div', 'lp-card');
            list.setAttribute('role', 'listbox');
            list.setAttribute('aria-label', 'Copies');
            found.forEach(function (ver, i) {
              var o = button('player-av-row lp-opt');
              o.setAttribute('role', 'option');
              o.setAttribute('aria-selected', String(i === at));
              o.setAttribute('tabindex', i === at ? '0' : '-1');
              var words = span('player-av-text');
              words.appendChild(span('player-av-main', [qualityOf(ver), sizeText(ver.size_bytes)].filter(Boolean).join(' · ')));
              words.appendChild(span('player-av-sub', ['Audio in ' + spokenLanguages(ver), agoText(ver.age_days)].filter(Boolean).join(' · ')));
              if (ver.waits) words.appendChild(span('player-av-sub', WAITS));
              if (ver.why) words.appendChild(span('player-av-sub', onlyPicked(ver)));
              o.appendChild(words);
              o.appendChild(icon('i-check', 'player-menu-tick'));
              o.addEventListener('click', function (ev) {
                ev.stopPropagation();
                if (yes.disabled) return;
                at = i;
                list.querySelectorAll('.lp-opt').forEach(function (x) { x.setAttribute('aria-selected', String(x === o)); });
                ctx.settle(show);
                said.textContent = effect.textContent;
              });
              list.appendChild(o);
            });
            arrows(list);
            ctx.settle(function () { box.textContent = ''; box.appendChild(list); });
            list.querySelector('.lp-opt[tabindex="0"]').focus();
            MM.tracks.fadeEnds(body);
          });
          box.appendChild(more);
          return box;
        }
      }

      function nothing() {
        var acts = [];
        if (scope === 'episode') acts.push(['Look at the whole season', function () { segEl.querySelector('[data-scope="season"]').click(); }]);
        if (code.length === 2 && !here('subs', code)) {
          acts.push(['Look for ' + name + ' subtitles', function () { ctx.back(); getSubs(code); }]);
        }
        body.appendChild(emptyBox('i-magnifying-glass', 'Nothing with ' + name + ' audio right now',
          'Copies come and go, so it is worth another try in a few days.', acts));
        said.textContent = 'Nothing with ' + name + ' audio right now.';
      }

      search();
      return { el: v, label: name + ' audio', gone: function () { alive = false; }, after: function () { MM.tracks.fadeEnds(body); } };
    }

    return {
      key: key,
      audioRows: audioRows,
      subtitleRows: subtitleRows,
      pageView: pageView,
      opened: function () { ask().catch(function () { /* the rows stand without it */ }); },
      closed: function () { clearTimeout(follow); follow = null; },
    };
  }

  MM.languages = { create: create, line: line };
})(window);
