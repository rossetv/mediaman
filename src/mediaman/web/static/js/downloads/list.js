/* The rows of the Downloads panel. A list that is read again keeps its rows, its scroll and the
 * keyboard: what changed is written over, a row whose place changed slides there, a new one fades
 * in and a gone one folds away. Every button says what it does in data-act, for panel.js to hear.
 *
 *   MM.downloads.list(box, home).draw(view, quiet)
 *
 * *box* is a <ul>; *home* takes the keyboard where its row has gone; *quiet* draws with no motion.
 * *view*: {items, admin, outage, stops, setup, asOf, loading, open, pressed, plans, busy, errors, answered, all}, the
 * items as GET /api/downloads gives them, in its order; open and pressed an item key, plans, busy,
 * errors and answered by item key, all by group. The open and the pressed row show however long their group.
 *
 *   MM.downloads.flow(box, wants, make, fill, quiet)
 *
 * The moving alone, for another list: *wants* are {k: its key, …} in order, make(want) builds a
 * row and fill(row, want) writes it over. *box* is positioned, and holds no other child.
 *   MM.downloads.poster(title, 'show' | 'film', url, className) is a title's small picture, or its tint.
 * Needs core/dom.js and downloads/say.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;
  var icon = window.MM.dom.icon;

  // [group, its heading, the rows shown before "Show n more"]; "back" has a fold of its own.
  var GROUPS = [['needs', 'Needs you', 8], ['ready', 'Ready to watch', 4], ['way', 'On the way', 6],
    ['looking', 'Still looking', 4], ['coming', 'Coming up', 4]];
  D.GROUPS = GROUPS; // the search heads its titles with these too
  var BUTTONS = {
    another: ['Try another copy', 'Asking…'], smaller: ['Smaller copy', 'Asking…'],
    make: ['', 'Deleting…'], resume: ['Resume', 'Resuming…'], look: ['Look now', 'Looking…'], room: ['Make room', 'Asking…'],
    use: ['Use it', 'Using it…'], stop: ['Cancel', ''], forget: ['Cancel request', ''], clear: ['Clear', ''], remove: ['Remove', 'Removing…'],
    reach: ['Try again', 'Trying…'], give: ['Put it there', 'Putting it there…'], clear_others: ['', 'Removing…']
  };
  var COUNTS = ['no', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'];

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

  function text(node, words) { if (node.textContent !== words) node.textContent = words; }

  /* Builds a part of a row anew only where what it is built from changed. */
  function put(node, from, build) {
    var sig = JSON.stringify(from);
    if (node._sig === sig) return;
    node._sig = sig;
    node.textContent = '';
    build().forEach(function (kid) { if (kid) node.appendChild(kid); });
  }

  function button(act, look, busy, label, meanwhile) {
    var words = BUTTONS[act] || [];
    var now = meanwhile || words[1];
    var b = el('button', 'btn btn--sm ' + look, null, { type: 'button', 'data-act': act, 'aria-busy': busy ? 'true' : null });
    var on = b;
    if (act === 'room' || act === 'room-no') {
      // Not now is never narrower than the Make room it takes the place of, whatever the font.
      b.setAttribute('data-as', act === 'room' && label ? label : BUTTONS.room[0]);
      on = b.appendChild(el('span', 'dlp-as'));
    }
    if (busy) on.appendChild(el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }));
    var said = document.createTextNode(busy && now ? now : label || words[0]);
    // Make room keeps its width while it asks: the ring alone is seen turning.
    on.appendChild(busy && act === 'room' ? el('span', 'sr-only', said) : said);
    return b;
  }

  function partId(item, part) { return 'dlp-' + part + '-' + item.key.replace(/[^\w-]/g, '-'); }

  function alertLine(words) { return words ? el('p', 'dlp-error', words, { role: 'alert' }) : null; }
  function fact(words) { return words ? el('p', 'dlp-fact', words) : null; }

  /* ── What one row holds ── */

  // The one button that gets a stuck title moving, the first of these its `can` offers.
  function fixOf(item) {
    if (!D.holds(item) || item.kept) return '';
    // One held for room that nothing can be cleared for can still be looked for again.
    return ['room', 'resume', 'another', 'look'].filter(function (a) { return item.can.indexOf(a) >= 0; })[0] || '';
  }

  function actions(item, view) {
    var busy = view.busy[item.key];
    var fix = fixOf(item);
    var out = [];
    function add(act, look, label, on) { out.push(button(act, look, on || busy === act, label)); }
    function can(act) { return item.can.indexOf(act) >= 0 && act !== fix; }
    var href = local(item.href);
    // Those of a copy that is asked about stand under the question.
    if (can('remove') && !item.kept) {
      var size = D.leftoverSize(item);
      add('remove', 'btn--danger', size ? 'Remove ' + size : item.leftovers ? 'Remove all ' + item.leftovers : '');
    }
    if (can('room')) add('room', 'btn--secondary', item.kept ? 'Make room for ' + D.roomFor(item) : '');
    if (can('resume')) add('resume', 'btn--secondary');
    if (can('look')) add('look', 'btn--secondary', '', item.looking);
    if (can('smaller')) add('smaller', 'btn--secondary');
    if (can('another')) add('another', 'btn--secondary');
    if (href) out.push(el('a', 'btn btn--sm btn--secondary', 'Open title', { href: href, 'data-act': 'open' }));
    if (can('clear')) add('clear', 'btn--secondary');
    if (can('stop')) {
      add('stop', 'dlp-quiet', D.searched(item) ? 'Stop looking' : '');
    }
    if (can('forget')) add('forget', 'dlp-quiet');
    return out.length ? el('div', 'dlp-acts', out) : null;
  }

  function watched(at) {
    if (!at) return 'never watched';
    var d = new Date(at);
    var month = d.toLocaleDateString('en-GB', { month: 'long' });
    return 'watched in ' + month + (d.getFullYear() === new Date(Date.now()).getFullYear() ? '' : ' ' + d.getFullYear());
  }

  /* "3 films", "1 season", or titles where both go. */
  function counted(titles) {
    var films = titles.filter(function (t) { return t.season == null; }).length;
    var word = films === titles.length ? 'film' : films ? 'title' : 'season';
    return titles.length + ' ' + word + (titles.length === 1 ? '' : 's');
  }

  function planOf(item, plan) {
    var n = plan.titles.length;
    var what = n === 1 ? 'this ' + counted(plan.titles).slice(2) : 'these ' + counted(plan.titles);
    var words = 'This deletes ' + what + ' for good (' + D.gb(plan.frees) + '). ' + (item.kept
      ? D.gb(plan.need) + ' more is needed for ' + D.roomFor(item) + ', then it carries on.'
      : item.title + ' needs ' + D.gb(plan.need) + ' more, then carries on.');
    if (plan.titles.some(function (t) { return t.copy === 'unchecked'; })) {
      words += ' Not checked whether ' + (n === 1 ? 'it' : 'they') + ' can be downloaded again.';
    }
    var stops = plan.stops || [];
    if (stops.length) {
      words += (stops.length === 1 ? ' A better copy of ' : ' Better copies of ') + D.names(stops) +
        (stops.length === 1 ? ' is still downloading. It stops first and is looked for again later.'
          : ' are still downloading. They stop first and are looked for again later.');
    }
    var rows = plan.titles.map(function (t) {
      var name = t.season == null ? t.title : t.title + ' · ' + (t.season === 0 ? 'Specials' : 'Season ' + t.season);
      return el('li', '', [
        poster(t.title, t.season == null ? 'film' : 'show', t.poster_url, 'dlp-plan__poster'),
        el('span', 'dlp-plan__text', [el('b', '', name), el('small', '', watched(t.watched_at))]),
        el('span', 'dlp-plan__size', D.gb(t.bytes))
      ]);
    });
    // Told to a screen reader as it comes, wherever the keyboard is.
    return el('div', 'dlp-plan', [el('p', 'dlp-fact', words, { role: 'alert' }), el('ul', '', rows)]);
  }

  /* The way to where an admin says whether the empty folder's disk is connected. */
  function answerOf(item) {
    var page = item.asks && item.asks.page;
    if (!page) return null;
    var link = el('a', 'btn btn--sm btn--primary', 'Open the library', { href: '/?you=' + page, 'data-act': 'open' });
    return el('div', 'dlp-acts', [link]);
  }

  // What would go to make its room. A question about a copy takes its place where no room can be made.
  function planFor(item, view) { return item.kept && item.can.indexOf('room') < 0 ? null : view.plans[item.key]; }

  /* The one answer for all the copies that are another show's which has them already. */
  function othersOf(item, others, busy) {
    var said = fact(D.othersSay(others));
    said.id = partId(item, 'others');
    var b = button('clear_others', 'btn--secondary', busy === 'clear_others', D.clears(others));
    b.disabled = !!busy && busy !== 'clear_others';
    b.setAttribute('aria-describedby', said.id);
    return [said, el('div', 'dlp-acts', [b])];
  }

  /* What stands under a stuck row without opening it. */
  function helpOf(item, view) {
    var plan = planFor(item, view);
    var busy = view.busy[item.key];
    var fix = fixOf(item);
    var error = alertLine(view.errors[item.key]);
    if (plan) {
      // Not now stands where Make room stood, and Delete always beyond its right edge: however far
      // the question moves the row up or down, no tap where Make room was can reach it.
      var buttons = el('div', 'dlp-acts dlp-acts--ask', [
        button('room-no', 'btn--secondary', false, 'Not now'),
        button('make', 'btn--danger', busy === 'make', 'Delete ' + counted(plan.titles))
      ]);
      return [error, el('div', 'dlp-ask', [planOf(item, plan), buttons],
        { role: 'group', tabindex: '-1', 'aria-label': 'Make room for ' + (item.kept ? D.roomFor(item) + ' of ' : '') + item.title })];
    }
    if (item.kept) {
      var others = item.can.indexOf('clear_others') >= 0 && item.kept.others;
      // What its name says goes first: the other show, where that lacks it.
      var gives = item.can.indexOf('give') >= 0;
      return [error, el('div', 'dlp-acts', ['give', 'use', 'remove'].filter(function (a) { return item.can.indexOf(a) >= 0; }).map(function (a) {
        var no = a === 'remove' && item.kept.found; // nothing is there to remove
        var b = button(a, a === (gives ? 'give' : 'use') ? 'btn--primary' : 'btn--secondary', busy === a, no ? 'Not this one' : '', no ? 'One moment…' : '');
        b.disabled = !!busy && busy !== a;
        b.setAttribute('aria-describedby', partId(item, 'file') + ' ' + partId(item, 'why'));
        return b;
      }))].concat(others ? othersOf(item, others, busy) : []);
    }
    return [error, fix ? el('div', 'dlp-acts', [button(fix, 'btn--primary', busy === fix)]) : null];
  }

  function episodesOf(item) {
    var eps = D.episodes(item);
    if (!eps) return [];
    var grid = eps.list.map(function (e) {
      var play = local(e.play);
      if (play) {
        return el('a', 'dlp-ep is-ready', String(e.n), { href: play, 'data-act': 'ep-' + e.n, 'aria-label': 'Play ' + e.name, title: e.name });
      }
      var moving = e.state === 'moving';
      var node = el('span', 'dlp-ep ' + (moving ? 'is-moving' : 'is-waiting'), [
        el('span', 'sr-only', e.name + ', ' + (moving ? 'downloading' : 'waiting')),
        el('span', '', String(e.n), { 'aria-hidden': 'true' })
      ], { title: e.name });
      // Of several downloads the percent is of all, and of no episode by itself.
      if (moving && typeof item.percent === 'number' && item.coming === undefined) node.style.setProperty('--dlp-done', Math.round(item.percent / 4) * 4 + '%');
      return node;
    });
    return [grid.length ? el('div', 'dlp-eps', grid, { role: 'group', 'aria-label': 'Episodes' }) : null, fact(eps.note)];
  }

  function seasonsOf(item) {
    if (!item.seasons || item.seasons.length < 2) return null;
    return el('ul', 'dlp-seasons', item.seasons.map(function (s) {
      var name = s.n === 0 ? 'Specials' : 'Season ' + s.n;
      return el('li', '', [el('b', '', name), el('span', '', D.seasonCount(item, s))]);
    }));
  }

  function insideOf(item, view) {
    // That a folder waits for a yes is on the row's own line already.
    var facts = item.asks && !D.holds(item) ? '' : D.facts(item, view.outage, view.setup);
    return [seasonsOf(item)].concat(episodesOf(item), [fact(facts), actions(item, view)]);
  }

  function makeRow() {
    var main = el('button', 'dlp-row__main', [
      el('span', 'dlp-row__art'),
      el('span', 'dlp-row__text', [
        el('span', 'dlp-row__name'), el('span', 'dlp-row__sub'), el('span', 'dlp-row__file'), el('span', 'dlp-row__why'),
        el('span', 'dlp-row__bar', el('i'), { 'aria-hidden': 'true' })
      ]),
      el('span', 'dlp-row__when')
    ], { type: 'button', 'data-act': 'fold', 'aria-expanded': 'false' });
    return el('li', 'dlp-row', [
      el('div', 'dlp-row__top', [main, el('span', 'dlp-row__go')]),
      el('div', 'dlp-row__help'),
      el('div', 'dlp-row__fold', el('div', '', el('div', 'dlp-row__in')))
    ]);
  }

  function fillRow(row, item, view) {
    var s = D.say(item, view.outage, view.setup);
    var needs = D.holds(item);
    var open = view.open === item.key && !planFor(item, view);
    var play = view.outage === 'unreached' || item.arriving ? '' : local(item.play);
    var part = function (name) { return row.querySelector('.dlp-row__' + name); };
    row.classList.toggle('is-needs', needs);
    row.classList.toggle('is-open', open);
    row.classList.toggle('can-play', !!play);
    row.classList.toggle('is-asking', needs && !!item.kept);
    // The question that takes another's place is not the one a finger already on its way meant.
    var asks = needs && item.kept ? item.kept.download : '';
    row._next = !!asks && row._asks !== undefined && row._asks !== asks;
    if (row._next) window.MM.dom.placed(row);
    row._asks = asks;
    part('main').setAttribute('aria-expanded', String(open));
    put(part('art'), [item.title, item.kind, item.poster_url], function () {
      return [poster(item.title, item.kind, item.poster_url, 'dlp-poster')];
    });
    text(part('name'), item.title);
    text(part('sub'), s.sub);
    var error = view.errors[item.key];
    // What the last press came to is no news once another has been refused: a question stays.
    var stale = error && (item.room || {}).said;
    var why = !stale ? D.why(item) : item.kept ? D.why(Object.assign({}, item, { room: {} })) : '';
    [['file', needs ? D.copyOf(item, view.answered[item.key] || 0) : ''], ['why', why]].forEach(function (said) {
      var node = part(said[0]);
      node.id = partId(item, said[0]);
      node.hidden = !said[1];
      text(node, said[1]);
    });
    var bar = part('bar');
    bar.hidden = s.pct == null;
    bar.classList.toggle('is-live', s.live);
    if (s.pct != null) bar.firstElementChild.style.transform = 'scaleX(' + Math.max(0, Math.min(100, s.pct)) / 100 + ')';
    // The Play button stands where the time would.
    var when = part('when');
    var words = play ? '' : s.when;
    when.hidden = !words;
    text(when, words);
    when.classList.toggle('is-soft', s.soft);
    when.classList.toggle('is-live', s.live && s.pct == null);
    put(part('go'), [play, item.title], function () {
      if (!play) return [];
      return [el('a', 'dlp-play', [icon('i-play'), 'Play'], { href: play, 'data-act': 'play', 'aria-label': 'Play ' + item.title })];
    });
    // Why a press failed is told under the row, open or shut.
    var help = part('help');
    var answer = answerOf(item);
    help.hidden = !needs && !error && !answer;
    var asked = needs && planFor(item, view) ? planFor(item, view).plan : '';
    // The second tap of a double tap on Make room must not answer what it asked.
    if (asked && asked !== help._asked) window.MM.dom.placed(help);
    help._ask = !!asked && asked !== help._asked;
    help._asked = asked;
    var holds = [needs && item.can, needs && item.kept, needs && planFor(item, view), needs && view.busy[item.key], error, item.asks];
    put(help, holds, function () { return (needs ? helpOf(item, view) : [alertLine(error)]).concat(answer); });
    // A row that shuts keeps what it held, to fold it away.
    if (open) {
      var held = [item, view.outage, view.busy[item.key], D.facts(item, view.outage, view.setup)];
      put(part('in'), held, function () { return insideOf(item, view); });
    }
  }

  /* ── What the list holds ── */

  function wantsOf(view) {
    var wants = D.notes(view.outage, view.stops, view.admin, view.asOf).map(function (note, i) {
      return { k: 'outage' + (i || ''), t: 'outage', note: note };
    });
    if (view.loading) return wants.concat([0, 1, 2].map(function (i) { return { k: 'skel' + i, t: 'skel' }; }));
    var items = view.items;
    // Under a note that something is out, an invitation to find something would jar.
    if (!items.length) return wants.length ? wants : [{ k: 'none', t: 'none' }];
    // What an admin has to act on stands under Needs you, a stuck copy from the background too.
    var of = function (group) { return items.filter(function (i) { return (D.holds(i) ? 'needs' : i.group) === group; }); };
    var row = function (item) { wants.push({ k: item.key, t: 'row', item: item }); };
    var kept = function (item) { return item.key === view.open || item.key === view.pressed; };
    GROUPS.forEach(function (g) {
      var these = of(g[0]);
      if (!these.length) return;
      wants.push({ k: 'head-' + g[0], t: 'head', words: g[1] });
      var few = these.filter(function (item, n) { return n < g[2] || kept(item); });
      // Never "Show 1 more": that one takes no more room than the button would.
      var long = these.length > few.length + 1;
      var cut = long && !view.all[g[0]];
      (cut ? few : these).forEach(row);
      if (long) wants.push({ k: 'more-' + g[0], t: 'more', g: g[0], open: !cut, words: cut ? 'Show ' + (these.length - few.length) + ' more' : 'Show fewer' });
    });
    var back = of('back');
    if (back.length) {
      var left = back.reduce(function (n, i) { return n + (i.state === 'kept' ? i.leftovers || i.folders || 1 : 0); }, 0);
      var words = 'In the background' + (left ? ' · ' + left + (left === 1 ? ' leftover' : ' leftovers') : '');
      wants.push({ k: 'more-back', t: 'more', g: 'back', open: !!view.all.back, words: words });
      (view.all.back ? back : back.filter(kept)).forEach(row);
    }
    return wants;
  }

  function make(want) {
    switch (want.t) {
      case 'row': return makeRow();
      case 'head': return el('li', 'dlp-head', null, { role: 'heading', 'aria-level': '3' });
      case 'more': return el('li', 'dlp-more' + (want.g === 'back' ? ' dlp-more--back' : ''));
      case 'skel': return el('li', 'dlp-skel', [el('span', 'skel'), el('span', '', [el('span', 'skel skel--line'), el('span', 'skel skel--line')])], { 'aria-hidden': 'true' });
      default: return el('li');
    }
  }

  function fill(node, want, view) {
    if (want.t === 'row') fillRow(node, want.item, view);
    else if (want.t === 'head') text(node, want.words);
    else if (want.t === 'more') {
      put(node, [want.words, want.open], function () {
        return [el('button', '', [want.words, icon('i-chevron-down')], { type: 'button', 'data-act': 'more', 'data-g': want.g, 'aria-expanded': String(want.open) })];
      });
    } else if (want.t === 'none') {
      put(node, [], function () {
        return [el('div', 'dlp-empty', [
          icon('i-film'), el('h3', '', 'Nothing on the way'), el('p', '', 'Ask for a film or a show and follow it here.'),
          el('button', 'btn btn--primary', [icon('i-magnifying-glass'), 'Find something'], { type: 'button', 'data-act': 'search' })
        ])];
      });
    } else if (want.t === 'outage') {
      var o = want.note;
      put(node, [o, view.busy.outage], function () {
        return [el('div', 'dlp-outage is-' + o.tone, [
          icon('i-triangle-exclamation'),
          el('span', 'dlp-outage__text', [el('b', '', o.title), o.line ? el('span', '', o.line) : null]),
          o.retry || o.link ? el('span', 'dlp-outage__acts', [
            o.retry ? button('reach', 'btn--secondary', view.busy.outage) : null,
            o.link ? el('a', 'btn btn--sm btn--secondary', o.link.text, { href: o.link.href, 'data-act': 'open' }) : null
          ]) : null
        ], { role: 'status' })];
      });
    }
  }

  /* ── Rows that move ── */

  function flow(box, wants, make, fill, quiet) {
    var have = {};
    var before = [];
    Array.prototype.slice.call(box.children).forEach(function (n) {
      if (n._gone) return;
      have[n.getAttribute('data-k')] = n;
      before.push(n.getAttribute('data-k'));
    });
    var keys = wants.map(function (w) { return w.k; });
    if (keys.join('\n') === before.join('\n')) {
      wants.forEach(function (w) { fill(have[w.k], w); });
      return;
    }
    var move = !quiet && !window.matchMedia('(prefers-reduced-motion: reduce)').matches && box.getClientRects().length > 0;
    var top = move ? box.getBoundingClientRect().top : 0;
    var height = move ? box.offsetHeight : 0;
    var was = {};
    if (move) {
      before.forEach(function (k) {
        var r = have[k].getBoundingClientRect();
        was[k] = { y: r.top - top, x: r.left, h: r.height };
      });
    }
    var gone = before.filter(function (k) { return keys.indexOf(k) < 0; }).map(function (k) { return have[k]; });
    var at = null;
    wants.forEach(function (w) {
      var node = have[w.k];
      if (!node) {
        node = make(w);
        node.setAttribute('data-k', w.k);
        node._new = true;
      }
      fill(node, w);
      var next = at ? at.nextSibling : box.firstChild;
      if (node !== next) box.insertBefore(node, next);
      at = node;
    });
    gone.forEach(function (node) {
      if (!move) { node.remove(); return; }
      var w = was[node.getAttribute('data-k')];
      node._gone = true;
      node.inert = true;
      Object.assign(node.style, { position: 'absolute', left: '0', right: '0', top: w.y + 'px', height: w.h + 'px', overflow: 'hidden' });
      node.animate({ opacity: [1, 0], transform: ['none', 'scale(.98)'] }, { duration: 140, easing: 'ease-out', fill: 'forwards' })
        .onfinish = function () { node.remove(); };
    });
    var all = Array.prototype.filter.call(box.children, function (n) { return !n._gone; });
    if (move) slide(box, all, was, height);
    all.forEach(function (n) { delete n._new; });
  }

  function slide(box, nodes, was, height) {
    var top = box.getBoundingClientRect().top;
    var push = getComputedStyle(document.documentElement).getPropertyValue('--ease-push').trim() || 'ease-out';
    var far = null;
    var most = 90;
    nodes.forEach(function (node) {
      if (node._new) {
        node.animate({ opacity: [0, 1], transform: ['translateY(6px)', 'none'] }, { duration: 220, delay: 60, easing: 'ease-out', fill: 'backwards' });
        return;
      }
      var w = was[node.getAttribute('data-k')];
      if (!w) return;
      var r = node.getBoundingClientRect();
      var dy = w.y - (r.top - top);
      var dx = w.x - r.left;
      if (Math.abs(dy) <= 0.5 && Math.abs(dx) <= 0.5) return;
      if (Math.abs(dy) > most) { most = Math.abs(dy); far = node; }
      node.animate({ transform: ['translate(' + dx + 'px,' + dy + 'px)', 'none'] }, { duration: 320, easing: push });
    });
    // The one that went furthest is lit on its way, so the eye can follow it.
    if (far) {
      far.classList.remove('is-travelling');
      void far.offsetWidth;
      far.classList.add('is-travelling');
    }
    if (Math.abs(box.offsetHeight - height) > 1) box.animate({ height: [height + 'px', box.offsetHeight + 'px'] }, { duration: 300, easing: push });
  }

  D.flow = flow;
  D.poster = poster;
  D.list = function (box, home) {
    return {
      /* Which rows there are, which are open and what each is told under it: what else changes moves no other row. */
      stands: function () {
        return Array.prototype.filter.call(box.children, function (n) { return !n._gone; }).map(function (n) {
          var help = n.querySelector('.dlp-row__help');
          return [n.getAttribute('data-k'), n.className, help && !help.hidden ? help.childElementCount + help.textContent : ''].join();
        }).join('\n');
      },
      draw: function (view, quiet) {
        var active = document.activeElement;
        var had = active && box.contains(active) ? { node: active, row: active.closest('[data-k]'), act: active.getAttribute('data-act') } : null;
        flow(box, wantsOf(view), make, function (node, want) { fill(node, want, view); }, quiet);
        // A question just asked, or asked anew, takes the keyboard from the button that asked it.
        var help = had && had.row && had.row.querySelector('.dlp-row__help');
        if (help && help._ask && !had.row._gone) {
          help.querySelector('.dlp-ask').focus({ preventScroll: true });
          return;
        }
        // Nor does a row that folds keep it on a button that is folded away.
        var folded = had && had.row && had.node.closest('.dlp-row__fold') && !had.row.classList.contains('is-open');
        if (!had || (document.activeElement === had.node && !folded && !(had.row && had.row._gone))) return;
        // A row that was moved, or a part of one that was built anew, has dropped the keyboard.
        var row = had.row && had.row.parentNode && !had.row._gone ? had.row : null;
        // Nor is a second Enter an answer to it.
        var act = folded || (row && row._next) ? 'fold' : had.act === 'room-no' ? 'room' : had.act;
        var back = !folded && had.node.isConnected && row && row.contains(had.node) ? had.node
          : row && (row.querySelector('[data-act="' + act + '"]') || row.querySelector('[data-act="fold"]'));
        (back || home).focus({ preventScroll: true });
      }
    };
  };
})();
