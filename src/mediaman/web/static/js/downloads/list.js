/* What the Downloads panel holds: a row for each title that is waited for, which opens in place,
 * what is not found yet under what comes, and at the foot what mediaman fetches by itself. Every
 * button says what it does in data-act, for panel.js to hear. A panel that is drawn again keeps
 * its rows, its scroll and the keyboard: only what changed is written over.
 *
 *   MM.downloads.draw(box, view, quiet)
 *
 * *view*: {come, look, quiet, admin, over, notes, speed, signedOut, loading, open, all, quietOpen,
 * busy, errors, copies}: the rows of GET /api/downloads/strip in the order to show them, one that
 * finished under the panel's eyes with state "ready"; *open* is the key of the open row; *busy*
 * and *errors* are by key. *quiet* draws with no motion.
 *
 *   MM.downloads.poster(title, 'show' | 'film', url, className) is a title's small picture, or its tint.
 *
 * Needs core/dom.js and downloads/say.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;
  var icon = window.MM.dom.icon;

  // Above this many waiting their turn, they fold into one row.
  var FOLD_OVER = 5;
  var COUNTS = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine'];
  var SLIDE_MS = 250;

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

  /* ── A row ── */

  function episodes(row, state) {
    return (row.eps || []).filter(function (e) { return e.state === state; });
  }

  /* What the poster plays: {href, label}, or null where nothing does. */
  function playable(row) {
    var first = episodes(row, 'there').filter(function (e) { return local(e.play); })[0];
    if (first) return { href: first.play, label: 'Play episode ' + first.n + ', ' + row.title };
    return local(row.play) ? { href: row.play, label: 'Play ' + row.title } : null;
  }

  function subLine(row, says, view) {
    var bits = [D.part(row), D.ready(row)];
    if (looked(row)) {
      var why = row.state === 'later' || !view.admin ? ''
        : row.hand_broken ? 'Your copy was broken. ' : row.hand_unfetched ? 'Your copy couldn’t be fetched. ' : row.none === 'rules' ? 'None fits your rules. ' : row.none === 'nothing' ? 'Nobody offers it yet. ' : '';
      bits.push(why + says.line);
    } else if (row.hand && view.admin && !says.done) {
      bits.push('The copy you chose' + (row.why === 'person_copy' ? '. The old one still plays' : ''));
    } else if (row.why === 'person_copy' && !says.done) bits.push('Another copy. The old one still plays');
    else if (row.why === 'new_ep') bits.push('New episode');
    else if (row.kind !== 'show') bits.push(says.line);
    return bits.filter(Boolean).join(' · ');
  }

  function askers(row) {
    var others = row.who || [];
    return others.length ? (row.mine ? 'You and ' : '') + others.join(' and ') + ' asked' : '';
  }

  function sizeOf(row) {
    var size = row.size;
    if (!size || row.state !== 'downloading' || !size.done) return '';
    return D.gb(size.done).replace(' GB', '') + ' of ' + D.gb(size.total);
  }

  function bar(row, says) {
    if (!says.bar) return null;
    var percent = Math.max(0, Math.min(100, row.percent || 0));
    return el('progress', 'watch-bar dl-bar' + (says.still ? ' is-still' : '') + (row.state === 'placing' && !says.still ? ' is-placing' : ''), null,
      { max: '100', value: String(percent), 'aria-label': row.title + ', ' + Math.round(percent) + ' percent', 'data-key': 'bar' });
  }

  /* A season's numbers: white ones play, grey ones are coming, a dashed one is not found yet. */
  function season(row, number, list) {
    return el('ul', 'dl-eps', list.map(function (e) {
      var name = 'Episode ' + e.n + (e.name ? ', ' + e.name : '');
      var tile = e.state === 'there' && local(e.play)
        ? el('a', 'dl-ep is-there', [String(e.n), icon('i-play')], { href: e.play, 'data-act': 'open', 'aria-label': 'Play ' + name.charAt(0).toLowerCase() + name.slice(1) })
        : el('span', 'dl-ep is-' + e.state, [
          el('span', '', String(e.n), { 'aria-hidden': 'true' }),
          el('span', 'sr-only', name + ', ' + (e.state === 'there' ? 'ready' : e.state === 'missing' ? 'not found yet' : 'coming'))
        ], { title: name });
      return el('li', '', tile, { 'data-key': 'ep' + e.n });
    }), { 'aria-label': 'Episodes of ' + (number ? 'season ' + number : 'the specials') });
  }

  function tiles(row) {
    var all = row.eps || [];
    if (!all.length) return [];
    var seasons = all.map(function (e) { return e.season; }).filter(function (n, i, a) { return a.indexOf(n) === i; });
    var out = [];
    seasons.forEach(function (number) {
      if (seasons.length > 1) out.push(note(number ? 'Season ' + number : 'Specials', { 'data-key': 'sn' + number }));
      var list = season(row, number, all.filter(function (e) { return e.season === number; }));
      list.setAttribute('data-key', 'eps' + number);
      out.push(list);
    });
    var missing = episodes(row, 'missing').map(function (e) { return e.n; });
    if (missing.length && row.state !== 'ready' && seasons.length === 1) {
      var again = D.when(row.next_look);
      out.push(note((missing.length === 1 ? 'Episode ' + missing[0] + ' isn’t' : 'Episodes ' + D.numbers(missing) + ' aren’t') +
        ' out there yet; mediaman ' + (again ? 'looks again ' + again : 'keeps looking') + '.', { 'data-key': 'missing' }));
    }
    return out;
  }

  function actions(row, says, view) {
    var look = looked(row);
    var out = [];
    var add = function (act, words, more) {
      out.push(button('btn btn--secondary btn--sm', words, Object.assign({ 'data-act': act, 'data-key': act }, more)));
    };
    var play = says.done && playable(row);
    if (play) out.push(el('a', 'btn btn--sm watch-btn--play la__play', [icon('i-play'), 'Play'], { href: play.href, 'data-act': 'open', 'data-key': 'play' }));
    if (view.admin && view.copies && row.copies && !says.done && row.state !== 'later') add('copies', look ? 'See the copies' : 'Other copies');
    if (view.admin && row.look && look) {
      var busy = view.busy[row.key];
      add('look', busy ? [el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), 'Looking…'] : 'Look now', busy ? { 'aria-disabled': 'true' } : {});
    }
    if (row.press && !says.done) add('stop', row.press === 'forget' ? 'Take back' : look ? 'Stop looking' : 'Stop');
    if (local(row.href)) out.push(el('a', 'btn btn--secondary btn--sm', row.kind === 'show' ? 'Open the show' : 'Open the film', { href: row.href, 'data-act': 'open', 'data-key': 'title' }));
    return el('div', 'la__acts', out, { 'data-key': 'acts' });
  }

  /* When a show is here. All of it has no time where some of it will not be there by then; how
     many will is told only where none waits, which may be in its turn or for room. */
  function wholeAt(row, line) {
    if (line.indexOf('Ready around') !== 0) return line;
    var when = line.replace('Ready', 'ready');
    if (!row.not_all) return 'All ' + when;
    var by = episodes(row, 'there').length + episodes(row, 'arriving').length;
    var counted = by && !episodes(row, 'waiting').length && by < (row.eps || []).length;
    return counted ? by + ' of ' + row.eps.length + ' ' + when : 'What’s coming is ' + when;
  }

  function inside(row, says, view) {
    var look = looked(row);
    var out = [];
    if (look) {
      // Where the line under the name has said why, only for how long is left to say.
      var since = view.admin && row.state === 'looking' && !row.hand_broken && !row.hand_unfetched && row.since;
      out.push(note(since ? 'Looking since ' + D.since(row.since) + '.' : D.why(row, view.admin), { 'data-key': 'why' }));
    }
    out = out.concat(tiles(row));
    if (!look && !says.done) {
      var meta = [];
      if (row.kind === 'show') meta.push(wholeAt(row, says.line));
      if (view.admin) meta.push(askers(row), sizeOf(row));
      if (!row.press) meta.push('Too late to stop');
      meta = meta.filter(Boolean).join(' · ');
      if (meta) out.push(note(meta, { 'data-key': 'meta' }));
    }
    out.push(actions(row, says, view));
    if (view.errors[row.key]) out.push(el('p', 'dl-error', view.errors[row.key], { role: 'alert', 'data-key': 'error' }));
    return el('div', 'la__body', out);
  }

  function rowOf(row, view) {
    var says = D.tell(row, view.over);
    var open = view.open === row.key;
    // One not out yet says when it is where the others say their time.
    var look = row.state === 'looking';
    var play = playable(row);
    var pic = el('span', 'la__poster', null);
    pic.appendChild(poster(row.title, row.kind, row.poster_url, 'la__art'));
    if (play) pic.appendChild(el('span', 'la__tri', icon('i-play')));
    var head = [
      play ? el('a', 'la__pic', pic, { href: play.href, 'data-act': 'open', 'data-key': 'pic-play', 'aria-label': play.label })
        : el('span', 'la__pic', pic, { 'aria-hidden': 'true', 'data-key': 'pic' }),
      button('la__row', [
        el('span', 'la__title', [row.title, row.year ? el('span', 'sr-only', ', ' + row.year) : null]),
        el('span', 'la__when' + (says.time ? ' is-time' : '') + (says.done ? ' is-ready' : ''), look
          ? [el('span', 'sr-only', says.big), icon('i-chevron-down', 'la__chev')]
          : says.time ? [el('span', '', says.big, { 'aria-hidden': 'true' }), el('span', 'sr-only', ', ready in ' + says.said)] : says.big),
        el('span', 'la__sub', subLine(row, says, view))
      ], { 'data-act': 'row', 'data-key': 'row', 'aria-expanded': String(open), 'aria-controls': 'dl-f-' + row.key }),
      bar(row, says)
    ].filter(Boolean);
    return el('li', 'la' + (open ? ' is-open' : '') + (says.done ? ' is-done' : ''), [
      el('div', 'la__head', head, { 'data-key': 'head' }),
      el('div', 'dl-fold' + (open ? ' is-open' : ''), el('div', 'dl-fold__in', inside(row, says, view)), { id: 'dl-f-' + row.key, 'data-key': 'fold' })
    ], { 'data-key': row.key });
  }

  /* ── The parts of the panel ── */

  function moreRow(waiting) {
    return el('li', 'la-more', button('la-more__b', [
      el('span', 'la-more__pics', waiting.slice(0, 4).map(function (row) { return poster(row.title, row.kind, row.poster_url, 'la__art'); }), { 'aria-hidden': 'true' }),
      el('span', '', waiting.length + ' more, waiting their turn'),
      icon('i-chevron-down')
    ], { 'data-act': 'all' }), { 'data-key': 'more' });
  }

  function lists(view) {
    var out = [];
    var waiting = view.all ? [] : view.come.filter(function (row) { return row.state === 'waiting'; });
    var folded = waiting.length > FOLD_OVER;
    if (folded) waiting = waiting.filter(function (row) { return row.key !== view.open; });
    var come = view.come.filter(function (row) { return !folded || waiting.indexOf(row) < 0; });
    var items = come.map(function (row) { return rowOf(row, view); });
    if (folded) items.push(moreRow(waiting));
    if (items.length) out.push(el('ul', 'la-list', items, { 'data-key': 'come' }));
    if (view.look.length) {
      if (view.come.length || view.look.length > 1) out.push(el('h3', 'yo-group__head', 'Not found yet', { 'data-key': 'looktitle' }));
      out.push(el('ul', 'la-list', view.look.map(function (row) { return rowOf(row, view); }), { 'data-key': 'look' }));
    }
    return out;
  }

  function noteOver(one, i) {
    var acts = [];
    if (one.retry) acts.push(button('btn btn--sm btn--secondary', 'Try again', { 'data-act': 'reach' }));
    if (one.space) acts.push(button('btn btn--sm btn--secondary', 'Open Storage', { 'data-act': 'space', 'data-space-open': '' }));
    if (one.link) acts.push(el('a', 'btn btn--sm btn--secondary', one.link.text, { href: one.link.href, 'data-act': 'open' }));
    return el('section', 'dl-stop', [
      el('span', 'dl-stop__ico', icon(one.icon || 'i-triangle-exclamation')),
      el('div', 'dl-stop__text', [el('h3', '', one.title), one.line ? el('p', '', one.line) : null])
    ].concat(acts), { 'data-key': 'note' + i, role: 'status' });
  }

  function emptyOf(view) {
    if (view.signedOut) {
      return el('div', 'dl-none', [
        el('h3', '', 'You’re signed out'), el('p', '', 'Sign in to see what is coming.'),
        el('a', 'btn btn--primary', 'Sign in', { href: '/login', 'data-act': 'open' })
      ], { 'data-key': 'none' });
    }
    return el('div', 'dl-none', [
      el('h3', '', 'Nothing to wait for'), el('p', '', 'What you ask for shows up here until you can watch it.'),
      button('btn btn--secondary', [icon('i-magnifying-glass'), 'Find something'], { 'data-act': 'search' })
    ], { 'data-key': 'none' });
  }

  function upkeep(view) {
    var list = view.quiet;
    var head = list.length === 1 ? 'A better file for ' + list[0].title + ' is coming by itself'
      : (COUNTS[list.length] || list.length) + ' better files are coming by themselves';
    return el('section', 'dl-quiet', [
      button('dl-quiet__head', [el('span', '', head), icon('i-chevron-down')], { 'data-act': 'quiet', 'data-key': 'quiethead', 'aria-expanded': String(view.quietOpen) }),
      el('div', 'dl-fold' + (view.quietOpen ? ' is-open' : ''), el('div', 'dl-fold__in', list.map(function (one) {
        var part = one.parts[0];
        var which = !part ? (list.length > 1 ? one.title + '. ' : '')
          : (list.length > 1 ? one.title + ', ' : '') + (part.season ? 'Season ' + part.season : 'Specials') + ', episode ' +
            D.numbers(one.parts.map(function (p) { return p.n; })) + (one.parts.length === 1 && part.name ? ', ' + part.name : '') + '. ';
        var says = D.tell({ state: 'downloading', percent: one.percent, left: one.left }, view.over);
        return el('div', 'dl-quiet__row', [
          el('p', '', which + (says.time ? 'Done in ' + says.said + '. ' : '') + 'The one you have plays until then.'),
          button('yo-mini', 'Stop', { 'data-act': 'quietstop', 'data-title-key': one.key, 'aria-label': 'Stop the better file for ' + one.title })
        ], { 'data-key': 'q' + one.key });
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
    var any = view.come.length || view.look.length;
    if (any) out = out.concat(lists(view));
    // Under a note that something is out, an invitation to find something would jar.
    else if (view.signedOut || !out.length) out.push(emptyOf(view));
    if (view.admin && view.quiet.length) out.push(upkeep(view));
    if (view.speed) out.push(el('p', 'dl-speed', view.speed, { 'data-key': 'speed' }));
    return out;
  }

  /* ── Drawing over what is there ── */

  // What a page adds to a node on its own, which a new drawing knows nothing of.
  var KEPT = { 'data-in': true, 'data-broken': true };

  function keyOf(node) { return node.nodeType === 1 ? node.getAttribute('data-key') : null; }

  function write(from, to, motion) {
    to.getAttributeNames().forEach(function (name) {
      if (from.getAttribute(name) !== to.getAttribute(name)) from.setAttribute(name, to.getAttribute(name));
    });
    from.getAttributeNames().forEach(function (name) {
      if (!to.hasAttribute(name) && !KEPT[name]) from.removeAttribute(name);
    });
    children(from, to, motion);
  }

  /* The children of *from* become those of *to*: one with the same data-key, or else in the same
     place and of the same kind, stays and is written over. */
  function children(from, to, motion) {
    var keyed = {};
    Array.prototype.forEach.call(from.childNodes, function (n) { if (keyOf(n) && !n._gone) keyed[keyOf(n)] = n; });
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
        if (node.nodeType === 1) write(hit, node, motion);
        else if (hit.textContent !== node.textContent) hit.textContent = node.textContent;
      } else {
        if (key && motion) node.setAttribute('data-in', '');
        from.insertBefore(node, at);
      }
    });
    while (at) {
      var next = after(at);
      if (!(keyOf(at) && keyed[keyOf(at)])) at.remove();
      at = next;
    }
    Object.keys(keyed).forEach(function (key) { leave(keyed[key], motion); });
  }

  /* A row that goes folds away; anything else is gone at once. */
  function leave(node, motion) {
    if (!motion || !node.classList.contains('la') || !node.animate) { node.remove(); return; }
    var height = node.offsetHeight;
    node._gone = true;
    node.inert = true;
    node.setAttribute('aria-hidden', 'true');
    node.style.overflow = 'hidden';
    node.animate({ height: [height + 'px', '0px'], opacity: [1, 0] }, { duration: SLIDE_MS, easing: 'ease-out', fill: 'forwards' })
      .onfinish = function () { node.remove(); };
  }

  function draw(box, view, quiet) {
    var motion = !quiet && !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var to = el('div', '', nodesOf(view));
    var keys = function (node) { return Array.prototype.map.call(node.querySelectorAll('.la'), function (li) { return li.getAttribute('data-key'); }); };
    var next = keys(to);
    // The next row's button comes to where the one of a row that goes stood.
    var gone = !quiet && keys(box).some(function (key) { return next.indexOf(key) < 0; });
    var still = gone ? window.MM.dom.moving(undefined, box) : null;
    var active = document.activeElement;
    var had = active && box.contains(active);
    children(box, to, motion);
    // A node that was moved has dropped the keyboard.
    if (had && box.contains(active) && document.activeElement !== active) active.focus({ preventScroll: true });
    if (still && motion) window.setTimeout(still, SLIDE_MS);
    else if (still) still();
    return !had || box.contains(document.activeElement);
  }

  D.draw = draw;
  D.poster = poster;
})();
