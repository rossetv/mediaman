/* What the Downloads page shows of what is waited for: one row of posters, the titles on their way
 * first, then those not found yet, then those not out; under the line of the open one a tray with
 * what is said of it and its buttons; and under all of it what mediaman fetches by itself. On a
 * phone the row scrolls sideways and the tray stands under it. Every button says what it does in
 * data-act, for panel.js to hear, and stands in a node whose data-row is its title. A page that is
 * drawn again keeps its posters, its scroll and the keyboard: only what changed is written over.
 *
 *   MM.downloads.draw(box, view, quiet)
 *
 * *view*: {rows, quiet, admin, over, notes, speed, signedOut, loading, open, all, quietOpen, busy,
 * errors, copies, season, room}: the rows of GET /api/downloads/strip in the order to show them, one
 * that finished under the person's eyes with state "ready"; *open* is the key of the open title;
 * *busy*, *errors* and *season* (the season shown, filled in here where none is chosen) are by key;
 * *room* gives what stands with a title waiting for room. *quiet* draws with no motion. A row may
 * say which step it is at, and an episode what brings it; without them less is said.
 *
 *   MM.downloads.poster(title, 'show' | 'film', url, className) is a title's small picture, or its tint.
 *
 * Needs core/dom.js, downloads/say.js and downloads/move.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;
  var icon = window.MM.dom.icon;

  var ACROSS = 6;
  // Above this many waiting their turn, they fold into one row.
  var FOLD_OVER = 5;
  var COUNTS = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine'];
  var SLIDE_MS = 250;
  var SVG_NS = 'http://www.w3.org/2000/svg';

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

  function button(cls, content, attrs) {
    return el('button', cls, content, Object.assign({ type: 'button' }, attrs));
  }

  function note(words, attrs) { return el('p', 'dl-note', words, attrs); }

  function looked(row) { return row.state === 'looking' || row.state === 'later'; }

  function lookingNow(row, view) { return row.state === 'looking' && !!(row.now || view.busy[row.key]); }

  function episodes(row, state) {
    return (row.eps || []).filter(function (e) { return e.state === state; });
  }

  /* What the poster plays: {href, label}, or null where nothing does. */
  function playable(row) {
    var first = episodes(row, 'there').filter(function (e) { return local(e.play); })[0];
    if (first) return { href: first.play, label: 'Play episode ' + first.n + ', ' + row.title };
    return local(row.play) ? { href: row.play, label: 'Play ' + row.title } : null;
  }

  function bar(row, says) {
    if (!says.bar) return null;
    // What is at its last steps is all here.
    var percent = row.state === 'placing' && !says.still ? 100 : Math.max(0, Math.min(100, row.percent || 0));
    var more = says.still ? ' is-still' : row.state === 'placing' ? ' is-placing' : '';
    // Hidden: in the poster's button its number would start the button's name.
    return el('progress', 'watch-bar dl-bar' + more, null,
      { max: '100', value: String(percent), 'aria-hidden': 'true', 'data-key': 'bar' });
  }

  /* A season's numbers: white ones play, blue ones are coming, grey ones wait, a dashed one is not
     found yet. */
  function numbers(row, view, number, list) {
    return el('ul', 'dl-eps', list.map(function (e) {
      var name = 'Episode ' + e.n + (e.name ? ', ' + e.name : '');
      var coming = e.state === 'arriving' && !D.stopped(row, view.over);
      var last = coming && D.step({ state: 'placing', step: e.step }, view.over);
      var percent = coming && typeof e.percent === 'number' ? e.percent : null;
      var said = e.state === 'there' ? 'ready' : e.state === 'missing' ? 'not found yet' : last ? 'almost ready'
        : coming ? 'downloading' + (percent === null ? '' : ', ' + percent + ' percent') : 'waits its turn';
      var tile = e.state === 'there' && local(e.play)
        ? el('a', 'dl-ep is-there', [String(e.n), icon('i-play')], { href: e.play, 'data-act': 'open', 'aria-label': 'Play ' + name.charAt(0).toLowerCase() + name.slice(1) })
        : el('span', 'dl-ep is-' + (e.state === 'arriving' && !coming ? 'waiting' : e.state), [
          el('span', '', String(e.n), { 'aria-hidden': 'true' }),
          el('span', 'sr-only', name + ', ' + said),
          percent === null ? null : el('progress', 'watch-bar dl-bar dl-ep__bar' + (last ? ' is-placing' : ''), null,
            { max: '100', value: String(percent), 'aria-hidden': 'true', 'data-key': 'bar' })
        ].filter(Boolean), { title: name + ', ' + said });
      return el('li', '', tile, { 'data-key': 'ep' + e.n });
    }), { 'aria-label': 'Episodes of ' + (number ? 'season ' + number : 'the specials'), 'data-key': 'eps' + number + '-' + row.key });
  }

  /* A show's episodes, of several seasons one at a time. */
  function ofShow(row, view) {
    var all = row.eps || [];
    if (!all.length) return [];
    var seasons = all.map(function (e) { return e.season; }).filter(function (n, i, a) { return a.indexOf(n) === i; })
      .sort(function (a, b) { return a - b; });
    var of = function (n) { return all.filter(function (e) { return e.season === n; }); };
    var on = view.season[row.key];
    var out = [];
    if (seasons.indexOf(on) < 0) {
      on = seasons.filter(function (n) { return of(n).some(function (e) { return e.state !== 'there'; }); })[0];
      if (on === undefined) on = seasons[0];
      // Kept, so that the season under one's eyes stays when its last episode lands.
      view.season[row.key] = on;
    }
    if (seasons.length > 1) {
      out.push(el('div', 'dl-seasons', seasons.map(function (n) {
        var list = of(n), here = list.filter(function (e) { return e.state === 'there'; }).length;
        return button('fpill' + (n === on ? ' on' : ''), [n ? 'Season ' + n : 'Specials', el('small', '', here === list.length ? 'all ' + here : here + ' of ' + list.length)],
          { 'data-act': 'season', 'data-season': String(n), 'data-key': 's' + n, 'aria-pressed': String(n === on) });
      }), { role: 'group', 'aria-label': 'Season', 'data-key': 'seasons' }));
    }
    var shown = of(on);
    out.push(numbers(row, view, on, shown));
    var missing = shown.filter(function (e) { return e.state === 'missing'; }).map(function (e) { return e.n; });
    if (missing.length && row.state !== 'ready') {
      var again = D.when((view.over && view.over.quota) || row.next_look);
      out.push(note(D.missing(row, missing, again, view.admin), { 'data-key': 'missing' }));
    }
    return out;
  }

  /* A copy that failed and stopped there: only an admin is told, and may try another. */
  function failed(row, view) {
    return view.admin && !!row.failure && row.state === 'getting' && !D.stopped(row, view.over);
  }

  /* ── The actions of a title, the one most wanted first and stopping last ── */

  function presses(row, says, view) {
    var look = looked(row);
    var out = [];
    var play = says.done && playable(row);
    if (play) out.push({ act: 'open', key: 'play', words: 'Play', icon: 'i-play', href: play.href, main: 'play' });
    var copies = view.admin && view.copies && row.copies && !says.done && row.state !== 'later'
      ? { act: 'copies', words: 'Other copies', icon: 'i-list', go: 'downloads/copies/' + row.key } : null;
    var now = view.admin && look && (row.look || lookingNow(row, view))
      ? { act: 'look', words: 'Look now', icon: 'i-magnifying-glass', busy: lookingNow(row, view), changes: true } : null;
    var another = failed(row, view) ? { act: 'another', words: 'Try another copy', icon: 'i-rotate-right', changes: true } : null;
    var main = another;
    if (!main && look && !says.done) main = row.none === 'rules' || row.hand_broken || row.hand_unfetched ? copies : now;
    if (main) {
      main.main = 'do';
      out.push(main);
    }
    [copies, now].forEach(function (p) { if (p && p !== main) out.push(p); });
    if (local(row.href)) out.push({ act: 'open', key: 'title', words: row.kind === 'show' ? 'Open the show' : 'Open the film', icon: row.kind === 'show' ? 'i-tv' : 'i-film', href: row.href });
    if (row.press && !says.done) {
      var stop = row.press === 'forget' ? 'Take back' : row.state === 'later' ? 'Stop waiting' : look ? 'Stop looking' : 'Stop';
      out.push({ act: 'stop', words: stop, icon: 'i-xmark', stop: true, changes: true });
    }
    return out;
  }

  function pressNode(p) {
    var mark = p.busy ? el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }) : icon(p.icon);
    var content = [mark, el('span', '', p.busy ? 'Looking…' : p.words)];
    var cls = 'tr__act' + (p.main ? ' is-' + p.main : '') + (p.stop ? ' is-stop' : '');
    var attrs = { 'data-act': p.act, 'data-key': p.key || p.act };
    if (p.go) attrs['data-you-go'] = p.go;
    if (p.changes) attrs['data-changes'] = '';
    if (p.href) return el('a', cls, content, Object.assign(attrs, { href: p.href }));
    if (p.busy) attrs['aria-disabled'] = 'true';
    return button(cls, content, attrs);
  }

  /* ── A poster, and the tray under its line ── */

  /* When it is looked for again, or comes out: the hour, or the day alone. */
  function short(row, view) {
    if (row.state === 'later') {
      var day = /(\d+\s\w+(?:\s\d{4})?)$/.exec(row.comes || '');
      return day ? day[1] : '';
    }
    var when = D.when((view.over && view.over.quota) || row.next_look).replace(/^tomorrow.*/, 'tomorrow');
    return when.charAt(0).toUpperCase() + when.slice(1);
  }

  /* A name both the tile and this page give a poster, so that it travels from one to the other. */
  function slug(text) { return String(text).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, ''); }

  function artOf(row) {
    var art = poster(row.title, row.kind, row.poster_url, 'sh__art');
    // Without a picture there is nothing to travel, and the move would wait for one.
    if (local(row.poster_url)) art.setAttribute('data-v', 'poster-' + slug(row.title));
    return art;
  }

  function tile(row, view) {
    var says = D.tell(row, view.over);
    var open = view.open === row.key;
    var look = looked(row);
    var play = playable(row);
    var now = lookingNow(row, view);
    var stopped = D.stopped(row, view.over);
    var step = D.step(row, view.over);
    var broke = failed(row, view);
    var when = look ? short(row, view) : '';
    // A poster has no room for "Waiting its turn".
    var word = broke ? 'Didn’t download' : now ? 'Looking…' : look ? when || (row.state === 'later' ? 'Not out yet' : 'Still looking')
      : row.state === 'waiting' ? says.short : says.big;
    var said = [word];
    if (row.state === 'later' && when) said = [el('span', '', word, { 'aria-hidden': 'true' }), el('span', 'sr-only', row.comes)];
    else if (look && when && !now) said = [el('span', 'sr-only', 'Looks again: '), word];
    else if (says.time && !broke) said = [el('span', '', word, { 'aria-hidden': 'true' }), el('span', 'sr-only', ', ready in ' + says.said)];
    var ready = D.ready(row).replace(' ready', '');
    if (ready) said.push(el('small', '', [ready, el('span', 'sr-only', ' ready')]));
    var pic = [
      artOf(row),
      broke ? el('span', 'sh__badge', icon('i-triangle-exclamation'), { 'aria-hidden': 'true', 'data-key': 'badge' }) : null,
      step ? el('span', 'sh__step', step, { 'data-key': 'step' }) : null,
      broke ? null : bar(row, says)
    ];
    var state = broke ? 'failed' : stopped ? 'held' : now ? 'now' : row.state + (row.step || '');
    return el('li', 'sh' + (open ? ' is-open' : ''), [
      button('sh__b', [
        el('span', 'sh__pic', pic.filter(Boolean)),
        el('span', 'sh__title', [row.title, row.year ? el('span', 'sr-only', ', ' + row.year) : null]),
        el('span', 'sh__word' + (says.done ? ' is-ready' : says.time ? ' is-time' : '') + (broke ? ' is-care' : ''), said)
      ], { 'data-act': 'row', 'data-key': 'row', 'aria-expanded': String(open), 'aria-controls': open ? 'dl-t-' + row.key : null, title: row.title }),
      play ? el('a', 'sh__play', icon('i-play'), { href: play.href, 'data-act': 'open', 'data-key': 'pic-play', 'aria-label': play.label }) : null
    ].filter(Boolean), { 'data-key': row.key, 'data-row': row.key, 'data-state': state });
  }

  /* A ring that fills with *percent*, or turns where nobody knows it: by attributes of the drawing,
     as the pages refuse a style. */
  function ring(percent) {
    var circle = function (cls, more) {
      var c = document.createElementNS(SVG_NS, 'circle');
      var attrs = Object.assign({ 'class': cls, cx: '10', cy: '10', r: '8' }, more);
      Object.keys(attrs).forEach(function (name) { c.setAttribute(name, attrs[name]); });
      return c;
    };
    var svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 20 20');
    svg.setAttribute('class', 'tr-ring' + (percent === null ? ' is-turning' : ''));
    svg.appendChild(circle('tr-ring__track'));
    svg.appendChild(circle('tr-ring__fill', { pathLength: '100', 'stroke-dasharray': (percent === null ? 28 : percent) + ' 100' }));
    return svg;
  }

  function steps(row, view) {
    var list = D.steps(row, view.over, view.admin);
    if (!list.length) return null;
    return el('ol', 'tr-steps', list.map(function (one, i) {
      var mark = one.is === 'done' ? icon('i-check') : one.is === 'next' ? el('i', '')
        : row.step === 'queued' ? icon('i-clock-regular') : ring(one.percent);
      var right = one.percent !== null ? one.percent + '%' : one.size;
      return el('li', 'tr-step is-' + one.is, [
        el('span', 'tr-step__mark', mark, { 'aria-hidden': 'true', 'data-key': 'm-' + one.is }),
        el('span', '', one.words),
        right ? el('small', '', right) : null
      ].filter(Boolean), { 'data-key': 'step' + i, 'aria-current': one.is === 'now' ? 'step' : null });
    }), { 'data-key': 'steps-' + row.key, 'aria-label': 'What is left to do' });
  }

  /* What of a show's episodes is at a last step, comes now and comes next. */
  function agenda(row, view) {
    var lines = D.agenda(row, view.over);
    if (!lines.length) return null;
    return el('dl', 'tr-now', lines.map(function (line) {
      var parts = [el('dt', '', line.label), el('dd', '', line.words), line.right ? el('dd', 'is-right', line.right) : null];
      return el('div', '', parts.filter(Boolean), { 'data-key': line.key });
    }), { 'data-key': 'now' });
  }

  function go(place, words) {
    return el('a', '', words, { href: '/?you=' + place, 'data-you-go': place });
  }

  /* "You and bob asked for it.", with the way to People; a viewer is told no names. */
  function askedBy(row, view) {
    var list = view.admin ? row.askers || [] : [];
    if (!list.length) return [];
    var own = row.mine ? list.length - 1 : list.length;
    var names = (row.who || []).slice(0, own);
    var all = (row.mine ? ['You'] : []).concat(names);
    if (!all.length) return [];
    var out = [];
    all.forEach(function (name, i) {
      if (i) out.push(i === all.length - 1 ? ' and ' : ', ');
      out.push(name === 'You' && row.mine && !i ? name : go('settings/users', name));
    });
    return out.concat(' asked for it.');
  }

  function sayLine(row, view, now) {
    var say = D.saying(row, view.over, view.admin, now);
    if (D.stopped(row, view.over) && view.admin && row.held === 'nzbget') say = 'Goes on by itself when NZBGet answers.';
    // The poster says only "Tomorrow": the hour is still to say, unless the episodes' words say it
    // or the last look is told in its place.
    var again = D.when((view.over && view.over.quota) || row.next_look);
    if (row.state === 'looking' && !now && !row.last_look && /^tomorrow/.test(again) && !(row.eps || []).length) say += ' Looks again ' + again + '.';
    var bits = [];
    if (failed(row, view)) bits.push(el('span', 'tr__care', row.failure, { 'data-key': 'care' }));
    else if (say) bits.push(say);
    if (view.admin && row.failure && !failed(row, view) && row.state === 'looking' && !now) {
      bits.push(' ', el('span', 'tr__care', row.failure, { 'data-key': 'care' }));
    }
    var asked = askedBy(row, view);
    if (asked.length) {
      if (bits.length) bits.push(' ');
      bits = bits.concat(asked);
    }
    return bits.length ? el('p', 'tr__say', bits, { 'data-key': 'say' }) : null;
  }

  function metaLine(row, view) {
    // Who asked stands in the line above.
    var meta = D.meta(view.admin && (row.askers || []).length ? Object.assign({}, row, { who: [] }) : row, view.over, view.admin);
    var from = view.admin && row.indexer && !looked(row) && row.state !== 'ready' ? row.indexer : null;
    if (!meta && !from) return null;
    var bits = meta ? [meta] : [];
    if (from) bits.push((meta ? ' · ' : '') + 'From ', go('downloads/indexer-' + from.id, from.name));
    return note(bits, { 'data-key': 'meta' });
  }

  /* A copy mediaman fetches by itself, with the title it is of where that one is open. */
  function quietOf(view, row) {
    return view.quiet.filter(function (one) { return one.key.replace(/(:better)?:copy$/, '') === row.key.replace(/:better$/, ''); });
  }

  function quietRow(view, one, named) {
    var part = one.parts[0];
    var which = !part ? (named ? one.title + '. ' : '')
      : (named ? one.title + ', ' : '') + (part.season ? 'Season ' + part.season : 'Specials') + ', episode ' +
        D.numbers(one.parts.map(function (p) { return p.n; })) + (one.parts.length === 1 && part.name ? ', ' + part.name : '') + '. ';
    var says = D.tell({ state: 'downloading', percent: one.percent, left: one.left }, view.over);
    var words = one.step === 'watched' ? 'It’s here. It takes the old one’s place once nobody is watching.'
      : (says.time ? 'Done in ' + says.said + '. ' : '') + 'The one you have plays until then.';
    return el('div', 'dl-quiet__row', [
      el('p', '', which + words),
      button('gl-btn yo-mini', 'Stop', { 'data-act': 'quietstop', 'data-title-key': one.key, 'data-changes': '', 'aria-label': 'Stop the better file for ' + one.title })
    ], { 'data-key': 'q' + one.key });
  }

  function tray(row, view, column) {
    var says = D.tell(row, view.over);
    var part = row.kind === 'show' ? D.part(row) : '';
    var sub = [row.kind === 'show' ? D.ready(row) : '', row.state === 'later' ? row.comes : ''].filter(Boolean).join(' · ');
    var now = lookingNow(row, view);
    var error = view.errors[row.key];
    var room = view.admin && row.state === 'room' && !D.stopped(row, view.over) && view.room ? view.room(row) : null;
    if (room) room.setAttribute('data-key', 'room');
    var out = [
      el('i', 'tr__tip', null, { 'aria-hidden': 'true', 'data-col': String(column), 'data-key': 'tip' }),
      el('h4', 'tr__title', [row.title, part ? el('span', '', part) : null], { 'data-key': 'name' }),
      sub ? el('p', 'dl-note tr__sub', sub, { 'data-key': 'sub' }) : null,
      sayLine(row, view, now),
      steps(row, view)
    ].concat(ofShow(row, view), [
      agenda(row, view),
      metaLine(row, view),
      room,
      error ? el('p', 'dl-error tr__error', [icon('i-circle-exclamation'), el('span', '', error)], { role: 'alert', 'data-key': 'error' }) : null,
      el('div', 'tr__acts', presses(row, says, view).map(pressNode), { 'data-key': 'acts' })
    ], quietOf(view, row).map(function (one) { return quietRow(view, one, false); }));
    return el('li', 'tr', out.filter(Boolean), { 'data-key': 'tray-' + row.key, 'data-row': row.key, id: 'dl-t-' + row.key });
  }

  /* ── The parts of the page ── */

  // On a phone the row is one line that scrolls sideways.
  function across() { return window.matchMedia('(max-width: 699.98px)').matches ? Infinity : ACROSS; }

  function moreRow(waiting) {
    return el('li', 'la-more', button('la-more__b', [
      el('span', 'la-more__pics', waiting.slice(0, 4).map(artOf), { 'aria-hidden': 'true' }),
      el('span', '', waiting.length + ' more, waiting their turn'),
      icon('i-chevron-down')
    ], { 'data-act': 'all' }), { 'data-key': 'more' });
  }

  /* The opened title's tray stands under the line of posters it is in. */
  function grid(rows, view, more) {
    var n = across(), out = [], due = null;
    rows.forEach(function (row, i) {
      out.push(tile(row, view));
      if (view.open === row.key) due = tray(row, view, i % n);
      if (due && (i % n === n - 1 || i === rows.length - 1)) {
        out.push(due);
        due = null;
      }
    });
    if (more) out.push(more);
    return el('ul', 'sh-grid', out, { 'data-key': 'come' });
  }

  /* The order they stand in: one that failed first, those still looked for and not out last. */
  function sorted(rows, view) {
    var rank = function (one) { return failed(one, view) ? -1 : one.state === 'later' ? 2 : one.state === 'looking' ? 1 : 0; };
    return rows.slice().sort(function (a, b) { return rank(a) - rank(b); });
  }

  function row(view) {
    var rows = sorted(view.rows, view);
    var waiting = view.all ? [] : rows.filter(function (one) { return one.state === 'waiting'; });
    var folded = waiting.length > FOLD_OVER;
    if (folded) waiting = waiting.filter(function (one) { return one.key !== view.open; });
    var shown = rows.filter(function (one) { return !folded || waiting.indexOf(one) < 0; });
    return [
      el('h3', 'yo-group__head dl-head', [el('span', '', 'On the way'), view.speed ? el('small', '', view.speed) : null], { 'data-key': 'h-come' }),
      grid(shown, view, folded ? moreRow(waiting) : null)
    ];
  }

  function noteOver(one, i) {
    var acts = [];
    if (one.retry) acts.push(button('gl-btn', 'Try again', { 'data-act': 'reach' }));
    if (one.go) acts.push(el('a', 'gl-btn', one.go.text, { href: '/?you=' + one.go.place, 'data-you-go': one.go.place }));
    else if (one.link) acts.push(el('a', 'gl-btn', one.link.text, { href: one.link.href, 'data-act': 'open' }));
    return el('section', 'st-note dl-stop', [
      el('span', 'st-note__ico', icon(one.icon || 'i-triangle-exclamation')),
      el('div', 'st-note__t', [el('h3', '', one.title), one.line ? el('p', '', one.line) : null])
    ].concat(acts), { 'data-key': 'note' + i, role: 'status' });
  }

  function emptyOf(view) {
    if (view.signedOut) {
      return el('div', 'dl-none', [
        el('h3', '', 'You’re signed out'), el('p', '', 'Sign in to see what is coming.'),
        el('a', 'gl-btn gl-btn--main', 'Sign in', { href: '/login', 'data-act': 'open' })
      ], { 'data-key': 'none' });
    }
    return el('div', 'dl-none', [
      el('h3', '', 'Nothing to wait for'), el('p', '', 'What you ask for shows here until it is ready.'),
      button('gl-btn gl-btn--main', 'Find something', { 'data-act': 'search' })
    ], { 'data-key': 'none' });
  }

  function upkeep(view) {
    var open = view.rows.filter(function (one) { return one.key === view.open; })[0];
    var here = open ? quietOf(view, open) : [];
    var list = view.quiet.filter(function (one) { return here.indexOf(one) < 0; });
    if (!list.length) return null;
    var head = list.length === 1 ? 'A better file for ' + list[0].title + (list[0].step === 'watched' ? ' is here and waits' : ' is coming by itself')
      : (COUNTS[list.length] || list.length) + ' better files are coming by themselves';
    return el('section', 'dl-quiet', [
      button('dl-quiet__head', [el('span', '', head), icon('i-chevron-down')], { 'data-act': 'quiet', 'data-key': 'quiethead', 'aria-expanded': String(view.quietOpen) }),
      el('div', 'dl-fold' + (view.quietOpen ? ' is-open' : ''), el('div', 'dl-fold__in', list.map(function (one) {
        return quietRow(view, one, list.length > 1);
      })), { 'data-key': 'quietfold' })
    ], { 'data-key': 'quiet' });
  }

  function nodesOf(view) {
    if (view.loading) {
      return [
        el('div', 'dl-skel', [el('span', 'skel'), el('span', 'skel')], { 'aria-hidden': 'true', 'data-key': 'skel' }),
        el('p', 'sr-only', 'One moment', { role: 'status', 'data-key': 'wait' })
      ];
    }
    var out = view.notes.map(noteOver);
    if (view.rows.length) out = out.concat(row(view));
    // Under a note that something is out, an invitation to find something would jar.
    else if (view.signedOut || (!out.length && !view.off)) out.push(emptyOf(view));
    var quiet = view.admin ? upkeep(view) : null;
    if (quiet) out.push(quiet);
    // With nothing on the way there is no heading for it to stand on.
    if (view.speed && !view.rows.length) out.push(el('p', 'dl-speed', view.speed, { 'data-key': 'speed' }));
    return out;
  }

  /* ── Drawing over what is there ── */

  // What a page adds to a node on its own, which a new drawing knows nothing of.
  var KEPT = { 'data-in': true, 'data-broken': true };

  function keyOf(node) { return node.nodeType === 1 ? node.getAttribute('data-key') : null; }

  /* *how* is {motion, fold, open}: *fold* is false where a tray that goes is not to fold itself
     away, *open* is the key of the open title. */
  function write(from, to, how) {
    to.getAttributeNames().forEach(function (name) {
      if (name === 'style') from.style.cssText = to.style.cssText;
      else if (from.getAttribute(name) !== to.getAttribute(name)) from.setAttribute(name, to.getAttribute(name));
    });
    from.getAttributeNames().forEach(function (name) {
      if (!to.hasAttribute(name) && !KEPT[name]) from.removeAttribute(name);
    });
    children(from, to, how);
  }

  /* The children of *from* become those of *to*: one with the same data-key, or else in the same
     place and of the same kind, stays and is written over. */
  function children(from, to, how) {
    var keyed = {};
    Array.prototype.forEach.call(from.childNodes, function (n) { if (keyOf(n) && !n._gone) keyed[keyOf(n)] = n; });
    var coming = {};
    Array.prototype.forEach.call(to.childNodes, function (n) { if (keyOf(n)) coming[keyOf(n)] = true; });
    // What goes leaves first: left to the end, what follows it would be moved past it.
    Object.keys(keyed).forEach(function (key) { if (!coming[key]) leave(keyed[key], how); });
    var at = from.firstChild;
    var after = function (node) {
      var next = node.nextSibling;
      while (next && next._gone) next = next.nextSibling;
      return next;
    };
    while (at && at._gone) at = at.nextSibling;
    Array.prototype.slice.call(to.childNodes).forEach(function (node) {
      var key = keyOf(node);
      var hit = key ? keyed[key] : at && !keyOf(at) && at.nodeType === node.nodeType && at.tagName === node.tagName ? at : null;
      if (hit) {
        if (key) delete keyed[key];
        if (hit !== at) from.insertBefore(hit, at);
        else at = after(at);
        if (node.nodeType === 1) write(hit, node, how);
        else if (hit.textContent !== node.textContent) hit.textContent = node.textContent;
      } else {
        // A tray grows into place instead.
        if (key && how.motion && !isTray(node)) node.setAttribute('data-in', '');
        from.insertBefore(node, at);
      }
    });
    while (at) {
      var next = after(at);
      at.remove();
      at = next;
    }
  }

  function isTray(node) { return node.nodeType === 1 && node.classList.contains('tr'); }

  /* A tray from nothing, and back to nothing: its height with its margins, which are the gap. */
  var SHUT = { height: '0px', paddingTop: '0px', paddingBottom: '0px', marginTop: '0px', marginBottom: '0px', opacity: 0 };
  var HELD_IN = 'inset(-10px 0 0 0)';

  function sized(node) {
    var style = getComputedStyle(node);
    var frame = { height: node.offsetHeight + 'px', opacity: 1 };
    ['paddingTop', 'paddingBottom', 'marginTop', 'marginBottom'].forEach(function (name) { frame[name] = style[name]; });
    return frame;
  }

  function slide(node, from, to, fill) {
    node._sliding = node.animate([Object.assign({ clipPath: HELD_IN }, from), Object.assign({ clipPath: HELD_IN }, to)],
      { duration: SLIDE_MS, easing: 'ease-out', fill: fill });
    return node._sliding;
  }

  /* A tray that closes folds away; anything else is gone at once. */
  function leave(node, how) {
    if (!how.fold || !isTray(node) || node.getAttribute('data-row') === how.open || !node.animate) { node.remove(); return; }
    var was = sized(node);
    node._gone = true;
    node.inert = true;
    node.setAttribute('aria-hidden', 'true');
    node.removeAttribute('id');
    slide(node, was, SHUT, 'forwards').onfinish = function () { node.remove(); };
  }

  function all(node, selector) {
    return Array.prototype.filter.call(node.querySelectorAll(selector), function (n) { return !n._gone; });
  }

  function titleOf(box, key) {
    return all(box, '.sh').filter(function (n) { return n.getAttribute('data-row') === key; })[0];
  }

  /* The tray there is, and which line of which group it stands under. */
  function trayOf(box) {
    var node = all(box, '.tr')[0];
    if (!node) return null;
    var group = node.parentNode, before = 0;
    for (var i = 0; group.children[i] !== node; i++) if (group.children[i].classList.contains('sh')) before++;
    return { node: node, row: node.getAttribute('data-row'), line: group.getAttribute('data-key') + ':' + Math.ceil(before / across()) };
  }

  /* The posters in sight, to hold the page still while what stands over them changes: what is
     nearest the middle first, the open title's poster and tray counting as one. That title is
     *mine*, the one being looked at, while more than half of it is in sight, or fills more than
     half of a view it is taller than. */
  function inSight(box, scroller) {
    if (!scroller.scrollTop) return [];
    var view = scroller.getBoundingClientRect();
    var middle = (view.top + view.bottom) / 2;
    var tray = all(box, '.tr')[0];
    return all(box, '.sh').map(function (n) {
      var r = n.getBoundingClientRect();
      var open = !!tray && n.getAttribute('data-row') === tray.getAttribute('data-row');
      var end = open ? tray.getBoundingClientRect().bottom : r.bottom;
      var shown = Math.min(end, view.bottom) - Math.max(r.top, view.top);
      return { key: n.getAttribute('data-row'), group: n.parentNode.getAttribute('data-key'), y: r.top,
        mine: open && shown > Math.min(end - r.top, view.bottom - view.top) / 2,
        seen: shown > 0, far: Math.max(0, r.top - middle, middle - end) - (open ? 0.5 : 0) };
    }).filter(function (n) { return n.seen; }).sort(function (a, b) { return a.far - b.far; });
  }

  /* The title being looked at is followed to another group; else what is held is the first that
     has kept its own. */
  function stay(box, scroller, seen) {
    var moved = function (n) {
      var now = titleOf(box, n.key);
      return !!now && now.parentNode.getAttribute('data-key') !== n.group;
    };
    var held = seen.filter(function (n) { return n.mine && moved(n); })[0] ||
      seen.filter(function (n) { return titleOf(box, n.key) && !moved(n); })[0];
    if (!held) return;
    var by = titleOf(box, held.key).getBoundingClientRect().top - held.y;
    if (by) scroller.scrollTop += by;
  }

  /* Brings an opened tray into sight, as far as that is needed, its poster staying in it. */
  function show(box, scroller, tray, motion) {
    var tile = tray.isConnected && titleOf(box, tray.getAttribute('data-row'));
    if (!tile || !scroller.scrollBy) return;
    var view = scroller.getBoundingClientRect(), under = tray.getBoundingClientRect(), pic = tile.getBoundingClientRect();
    var top = view.top + 8;
    var by = under.bottom - (view.bottom - 12);
    if (by > 0) by = Math.min(by, Math.max(0, pic.bottom - top - 80));
    else by = Math.min(0, pic.top - top);
    if (by) scroller.scrollBy({ top: by, behavior: motion ? 'smooth' : 'auto' });
  }

  function openUp(box, scroller, tray, motion) {
    if (!motion || !tray.animate) { show(box, scroller, tray, motion); return; }
    slide(tray, SHUT, sized(tray), 'none').onfinish = function () {
      tray._sliding = null;
      show(box, scroller, tray, motion);
    };
  }

  /* The control like the one *at* tells of, in the title's tray or else on its poster. */
  function again(box, at) {
    var tile = at.row && titleOf(box, at.row);
    if (!tile) return null;
    var tray = at.tray && all(box, '.tr').filter(function (n) { return n.getAttribute('data-row') === at.row; })[0];
    var same = at.key && (tray || (!at.tray && tile));
    return (same && same.querySelector('[data-key="' + at.key + '"]')) || tile.querySelector('[data-act="row"]');
  }

  function gone(node, box) {
    for (var a = node; a && a !== box; a = a.parentNode) if (a._gone) return true;
    return false;
  }

  /* What stands in the panel and under which heading: a change of the list, not of what is said. */
  function shape(node) {
    return all(node, '.sh, .dl-head, .la-more, .dl-stop, .dl-quiet, .dl-none').map(function (n) {
      return (n.getAttribute('data-row') || n.getAttribute('data-key')) + '@' + n.parentNode.getAttribute('data-key');
    }).join(' ');
  }

  /* A tray still opening or shutting is stopped where the list changes: the list's move takes it. */
  function settle(box) {
    Array.prototype.forEach.call(box.querySelectorAll('.tr'), function (n) {
      if (!n._sliding) return;
      if (n._sliding.cancel) n._sliding.cancel();
      n._sliding = null;
      if (n._gone) n.remove();
    });
  }

  function draw(box, view, quiet) {
    var motion = !quiet && !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var scroller = (box.closest && box.closest('.stx__body')) || box;
    var to = el('div', '', nodesOf(view));
    var was = trayOf(box), is = trayOf(to);
    // Another poster of the same line: the tray stays, and what it holds changes.
    if (was && is && was.row !== is.row && was.line === is.line) was.node.setAttribute('data-key', is.node.getAttribute('data-key'));
    // Not on the first drawing, which opens straight into its shape.
    var opened = !quiet && is && (!was || was.row !== is.row) && !!box.querySelector('.sh');
    var titles = function (node) { return all(node, '.sh').map(function (li) { return li.getAttribute('data-row'); }); };
    var next = titles(to);
    // The next title's button comes to where the one of a title that goes stood.
    var left = !quiet && titles(box).some(function (key) { return next.indexOf(key) < 0; });
    var still = left ? window.MM.dom.moving(undefined, scroller) : null;
    var active = document.activeElement;
    var had = active && box.contains(active);
    var at = null;
    if (had) {
      var owner = active.closest('[data-row]');
      at = { row: owner && owner.getAttribute('data-row'), key: active.getAttribute('data-key'), tray: !!active.closest('.tr') };
    }
    var seen = !quiet && !opened ? inSight(box, scroller) : [];
    // A panel still loading has nothing to move from.
    var before = motion && box.firstChild && !box.querySelector('.dl-skel') ? D.moves.take(box) : null;
    var changed = !!before && shape(box) !== shape(to);
    // One thing moves at a time: a tray's own opening or shutting, or else the list.
    var sliding = Array.prototype.some.call(box.querySelectorAll('.tr'), function (n) { return n._sliding; });
    var places = !!before && (changed || ((was && was.row) === (is && is.row) && !sliding));
    if (changed) settle(box);
    children(box, to, { motion: motion, fold: motion && !changed, open: is && is.row });
    // What moves.run brings in does not fade in by itself as well.
    if (places) all(box, '.sh, .dl-head, .sh__badge, .sh__step, .sh__play').forEach(function (n) { n.removeAttribute('data-in'); });
    stay(box, scroller, seen);
    if (had) {
      var held = box.contains(active) && !gone(active, box) ? active : again(box, at);
      // A node that was moved has dropped the keyboard.
      if (held && document.activeElement !== held) held.focus({ preventScroll: true });
    }
    if (opened) {
      var tray = all(box, '.tr')[0];
      // Its buttons may come under a finger: the second tap of a double tap is not theirs.
      window.MM.dom.placed(tray, 'mine');
      if (changed || (was && was.line === is.line)) show(box, scroller, tray, motion);
      else openUp(box, scroller, tray, motion);
    }
    // Last: all that is read above is read where it will rest.
    if (before) D.moves.run(box, before, places);
    if (still && motion) window.setTimeout(still, changed ? D.moves.FAR_MS : SLIDE_MS);
    else if (still) still();
    return !had || (box.contains(document.activeElement) && !gone(document.activeElement, box));
  }

  D.draw = draw;
  D.poster = poster;
  D.sorted = sorted;
})();
