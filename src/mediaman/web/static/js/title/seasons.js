/* Title page: the list of a show's seasons, each with how it stands and its one press. Alike
 * neighbours of a long show fold into one row of numbered tiles, and a season or an episode is
 * found by number or name. On window.MM.title.seasons:
 *
 *   draw(host)   draws the section into *host*, and called again draws over it in place
 *   open(n)      opens season *n* and goes to it
 *
 * Reads MM.title.page and says what MM.title.words says. Needs title/episodes.js for an opened
 * season and watch/core.js.
 */
(function () {
  'use strict';

  var MM = window.MM;
  MM.title = MM.title || {};

  var FIND_FROM = 12;   // a show of more seasons than this folds and can be searched
  var FOLD_FROM = 3;    // alike neighbours fewer than this stay rows of their own
  var MOST_HITS = 7;
  var SEARCH_MS = 200;
  var FOLD_MS = 280;    // as --dur-slow has it
  var letRoomGo = function () {}; // gives up the room kept at the page's end: see holdRoom
  var SVG = 'http://www.w3.org/2000/svg';
  var ICONS = { here: 'i-check', wait: 'i-clock-regular', room: 'i-hard-drive', look: 'i-magnifying-glass', lost: 'i-magnifying-glass', bad: 'i-circle-exclamation' };
  var DISCS = { here: 'is-here', wait: 'is-wait', room: 'is-wait', look: 'is-wait is-live', lost: 'is-wait', bad: 'is-bad', off: 'is-off' };

  var host = null;
  var title = null;     // the title the state below is of
  var opened = {};      // by season number
  var back = null;      // what was open of the title that a Back is about to draw
  var closing = {};
  var runsOpen = {};    // by the first season of the run
  var picked = {};      // the season shown under a run's tiles, by the run's first
  var refused = {};     // why a press on a season did nothing, by number: { text, again }
  var sending = {};     // presses on their way, by season number, "rest" or "run<first>"
  var find = '';
  var names = null;     // the server's episodes of that name: { q, items }
  var sought = null;    // the episode found in a season that opens nothing: {season, episode, name, whole}
  var searching = null; // the timer before the next one is asked

  function page() { return MM.title.page; }
  var el = MM.dom.el;
  function episodes() { return MM.title.episodes; }

  /* The ref the season and find routes take: a pick's or a recommendation's title has another. */
  function ref() {
    var d = page().data();
    return d.library_ref || d.tmdb_ref || page().ref();
  }

  /* ── Drawing over what stands ── */

  function text(node, value) {
    if (node.textContent !== value) node.textContent = value;
  }

  function attr(node, name, value) {
    if (value === null) node.removeAttribute(name);
    else if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  }

  /* The children of *parent*, one for each of *items*: those of a key that stays are the same
     nodes, so the focus, the scroll and what is easing in them live on. */
  function keyed(parent, items, key, make, paint) {
    var old = {};
    var keys = items.map(key);
    Array.prototype.slice.call(parent.children).forEach(function (node) {
      var k = node.getAttribute('data-k');
      if (keys.indexOf(k) < 0) node.remove();
      else old[k] = node;
    });
    items.forEach(function (item, i) {
      var node = old[keys[i]];
      if (!node) {
        node = make(item);
        node.setAttribute('data-k', keys[i]);
      }
      // Only what is out of place moves: a node taken out loses the focus.
      if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null);
      paint(node, item);
    });
  }

  /* ── The seasons ── */

  function all() {
    var d = page().data();
    var now = page().now();
    var by = {};
    function add(number) { return by[number] || (by[number] = { number: number, name: '', own: '', key: null, now: null }); }
    (d.seasons || []).concat(d.more_seasons || []).forEach(function (one) {
      var s = add(one.number);
      ['key', 'selected', 'summary', 'year', 'air_date', 'watched', 'episode_count'].forEach(function (k) { s[k] = one[k]; });
      s.own = one.name && !/^(Season \d+|Specials)$/.test(one.name) ? one.name : '';
    });
    (now && now.seasons || []).forEach(function (one) { add(one.number).now = one; });
    return Object.keys(by).map(Number)
      // Specials come last.
      .sort(function (a, b) { return (a || 1e9) - (b || 1e9); })
      .map(function (n) {
        by[n].name = n ? 'Season ' + n : 'Specials';
        return by[n];
      });
  }

  function byNumber(number) { return all().filter(function (s) { return s.number === number; })[0] || null; }

  function size(s) { return (s.now && (s.now.all || s.now.out)) || s.episode_count || 0; }

  /* Whether something of it can be watched: Plex lists it, though the downloader may have no file of it. */
  function here(s) { return !!s.key || !!s.now && s.now.have > 0; }

  /* A viewer opens what has something here; an admin also what is on its way, to switch it. */
  function openable(s) {
    if (here(s)) return true;
    var n = s.now;
    return !!(page().admin && n && n.asked && !n.refusal && n.all);
  }

  function words(s) {
    var now = page().now();
    if (s.now) return MM.title.words.season(episodes().stands(s), page().admin, now, s);
    // Before `now` is read, or of a season it does not know: what the title's answer holds.
    return { mark: s.key ? 'here' : 'off', pct: null, text: '', bad: false, press: null };
  }

  /* The season the show opens on by itself. */
  function next(s) { return !!s.selected && !!page().data().play; }

  function reset() {
    var d = page().data();
    title = page().ref();
    letRoomGo();
    var was = back && back.ref === title ? back : {};
    opened = was.opened || {};
    closing = {};
    runsOpen = was.runsOpen || {};
    picked = was.picked || {};
    refused = {};
    sending = {};
    find = '';
    names = null;
    sought = null;
    clearTimeout(searching);
    episodes().reset(was.episodes);
    if (!was.ref) (d.seasons || []).forEach(function (s) { if (s.selected && d.play) opened[s.number] = true; });
  }

  /* ── The section ── */

  function draw(into) {
    host = into;
    if (!page().data()) return;
    if (title !== page().ref()) {
      reset();
      host.textContent = '';
    }
    back = null;
    var list = all();
    var section = host.querySelector('.tl-seasons');
    if (!list.length) {
      if (section) section.remove();
      return;
    }
    if (!section) {
      // Built anew, the page may have been away a while: the open seasons are read again.
      episodes().stale();
      section = host.appendChild(build());
    }
    var active = document.activeElement;
    var had = seasonOf(active);
    // Of a press on one episode the focus stays with that episode: never on a press for more.
    var own = '.sl__row > .tl-get, .sl__row > .ttl-link';
    var row = had !== null && active.closest('.ep-miss');
    var after = had !== null && active.matches(own) ? own : row ? '[data-episode="' + row.getAttribute('data-episode') + '"]' : null;
    var numbered = list.filter(function (s) { return s.number; });
    var many = numbered.length > FIND_FROM;
    var head = section.firstChild;
    head.querySelector('.sl-find').hidden = !many;
    head.querySelector('.sl-find').classList.toggle('has-q', !!find);
    var others = head.querySelector('.tl-rest');
    var onRest = active === others;
    rest(others, list);
    var found = many && find.trim() ? hits(list) : null;
    var sum = section.querySelector('.sl-sum');
    sum.hidden = !many || !!found;
    if (many) {
      var whole = numbered.filter(function (s) { return s.now && s.now.status === 'held' && !s.now.checks; }).length;
      text(sum, whole + ' of ' + numbered.length + ' seasons here');
    }
    results(section.querySelector('.sl-found'), found);
    var ul = section.querySelector('.sl--all');
    ul.hidden = !!found;
    // It is of the whole list, and would stand between the field and what was found.
    if (found) others.hidden = true;
    if (!found) rows(ul, many ? runs(list) : list.map(function (s) { return [s]; }));
    // A press that took its own button away leaves the focus in the list.
    if (onRest && others.hidden) focus(list[0].number);
    else if (had !== null && !host.contains(document.activeElement)) focus(had, after);
  }

  /* The season of the row that holds *node*, a run's its first; null for none. */
  function seasonOf(node) {
    var li = node && node.closest && node.closest('.sl__s');
    var n = li && (li.id ? li.id.slice('sl-'.length) : li.getAttribute('data-run'));
    return n ? Number(n) : null;
  }

  function build() {
    var input = el('input', null, null, { type: 'search', placeholder: 'Season or episode', autocomplete: 'off', spellcheck: 'false', 'aria-label': 'Find a season or an episode by number or name' });
    var clear = el('button', 'hx-x', MM.dom.icon('i-xmark'), { type: 'button', 'aria-label': 'Clear' });
    input.addEventListener('input', function () { seek(input.value); });
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || !input.value) return;
      // Escape empties the field, and only an empty one lets it close the title.
      e.preventDefault();
      e.stopPropagation();
      input.value = '';
      seek('');
    });
    clear.addEventListener('click', function () {
      input.value = '';
      seek('');
      input.focus();
    });
    var others = el('button', 'btn btn--sm btn--ghost tl-rest', null, { type: 'button' });
    others.addEventListener('click', function () {
      var list = askable(all()).filter(ofMany);
      var d = page().data();
      var now = page().now();
      // A show of which nothing is here or asked for, and not followed yet, is asked for whole.
      var whole = !now.tracked && !d.in_library && all().every(function (s) { return !s.now || (!s.now.asked && !s.now.have); });
      ask('rest', whole ? null : list.map(number), list, others);
    });
    return el('section', 'tl-seasons', [
      el('div', 'ttl__sec-head', [el('h2', 'ttl__sec-title', 'Seasons'), el('div', 'hx-search sl-find', [MM.dom.icon('i-magnifying-glass'), input, clear]), others]),
      el('p', 'sl-sum'),
      el('div', 'sl-found', null, { role: 'region', 'aria-live': 'polite', 'aria-label': 'Found' }),
      el('ul', 'sl sl--all')
    ]);
  }

  function number(s) { return s.number; }
  /* Whether a press for many seasons asks for *s* too: one an admin deleted comes back by its own. */
  function ofMany(s) { return s.now.status !== 'not_out' && s.now.refusal !== 'removed'; }
  function askable(list) { return list.filter(function (s) { return s.number && s.now && s.now.askable; }); }

  /* Whether asking works at all just now, as the title's button has it. */
  function takes() {
    var d = page().data();
    return !!(d.download || d.seasons_request) && MM.title.words.takes(page().now() || {});
  }

  function nothing(list) { return !list.some(function (s) { return here(s) || (s.now && s.now.part); }); }

  /* What "Get all" and "Get the other" ask for, every season out that can be asked for; none
     where neither is offered. */
  function others(list) {
    var can = askable(list).filter(ofMany);
    // With a few seasons and none of them here, the title's own button gets the whole show.
    return takes() && can.length > 1 && !(nothing(list) && can.length <= 5) ? can : [];
  }

  function rest(button, list) {
    var can = others(list);
    button.hidden = !can.length;
    var all = nothing(list) && !list.some(function (s) { return s.now && s.now.refusal === 'removed'; });
    text(button, (all ? 'Get all ' : 'Get the other ') + can.length);
    attr(button, 'aria-disabled', sending.rest ? 'true' : null);
  }

  /* ── Folding ── */

  function kind(s) {
    var n = s.now;
    if (!n || !s.number || next(s) || refused[s.number] !== undefined) return null;
    if (n.part) {
      var waits = (n.part.state === 'searching' || n.part.state === 'queued') && !n.part.stuck && !n.have && !n.checks;
      return waits ? 'way|' + n.status + '|' + n.part.state : null;
    }
    if (n.status === 'held') return n.refusal || n.checks ? null : 'here';
    if (n.status !== 'not_asked' || !n.askable) return null;
    return n.evicted ? 'evicted|' + n.evicted.said : n.refusal || 'none';
  }

  function runs(list) {
    var grouped = [];
    var last = null;
    var before = null;
    list.forEach(function (s) {
      var k = kind(s);
      if (k && k === before && s.number === last[last.length - 1].number + 1) last.push(s);
      else grouped.push(last = [s]);
      before = k;
    });
    return grouped.reduce(function (folded, r) {
      return folded.concat(r.length >= FOLD_FROM ? [r] : r.map(function (s) { return [s]; }));
    }, []);
  }

  function rows(ul, list) {
    keyed(ul, list, function (r) { return (r.length > 1 ? 'run' : 's') + r[0].number; }, function (r) {
      return r.length > 1 ? runRow(r[0].number) : el('li', 'sl__s', null, { id: 'sl-' + r[0].number });
    }, function (li, r) {
      if (r.length > 1) paintRun(li, r);
      else paintSeason(li, r[0]);
    });
  }

  /* ── A season's row ── */

  function paintSeason(li, s) {
    var w = words(s);
    var can = openable(s);
    var on = can && !!opened[s.number];
    var found = !can && sought && sought.season === s.number ? sought : null;
    var row = li.firstChild;
    var stood = !!row;
    if (!row) {
      row = li.appendChild(el('div', 'sl__row'));
      li.appendChild(el('div', 'sl-fold', el('div')));
    }
    var head = row.querySelector('.sl__open');
    if (!head || (head.tagName === 'BUTTON') !== can) {
      var made = can ? el('button', 'sl__open', null, { type: 'button' }) : el('div', 'sl__open');
      made.appendChild(el('span', 'gl'));
      made.appendChild(el('span', 'sl__t', [el('b'), el('small'), el('small')]));
      if (can) made.addEventListener('click', function () { toggle(s.number); });
      if (head) head.replaceWith(made);
      else row.appendChild(made);
      head = made;
    }
    li.classList.toggle('is-open', on);
    row.classList.toggle('is-away', w.mark === 'off');
    attr(head, 'aria-expanded', can ? String(on) : null);
    mark(head, w, s);
    var name = head.querySelector('b');
    var said = s.name + (s.own ? ' ' + s.own : '');
    if (name.textContent !== said) {
      name.textContent = s.name;
      if (s.own) name.append(' ', el('i', null, s.own));
    }
    var small = head.querySelector('small');
    var why = refused[s.number];
    text(small, why ? why.text : w.text);
    small.classList.toggle('is-bad', !why && w.bad);
    small.classList.toggle('tl-err', !!why);
    attr(small, 'role', why ? 'alert' : null);
    text(small.nextSibling, MM.title.words.unlisted(s.now, page().now()));
    press(row, s, w);
    var chev = row.querySelector('.sl__chev');
    if (can && !chev) row.appendChild(MM.dom.icon('i-chevron-down', 'sl__chev'));
    else if (!can && chev) chev.remove();
    fold(li.lastChild, s, on || !!found, stood, found);
  }

  function mark(head, w, s) {
    var gl = head.firstChild;
    var clock = w.mark === 'off' && s.now && s.now.status === 'not_out';
    var ring = w.mark === 'part' || w.mark === 'dl';
    var sig = w.mark + (clock ? '-soon' : '');
    if (gl.getAttribute('data-mark') !== sig) {
      var made = ring ? ringMark(w.mark) : el('span', 'gl ' + DISCS[w.mark], ICONS[w.mark] ? MM.dom.icon(ICONS[w.mark]) : clock ? MM.dom.icon('i-clock-regular') : null);
      made.setAttribute('data-mark', sig);
      made.setAttribute('aria-hidden', 'true');
      gl.replaceWith(made);
      gl = made;
    }
    if (ring) gl.childNodes[1].style.strokeDashoffset = (100 - (w.pct || 0)).toFixed(1);
  }

  function svg(tag, attrs) {
    var node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    return node;
  }

  function ringMark(kind_) {
    var box = svg('svg', { 'class': 'gl gl--ring is-' + kind_, viewBox: '0 0 30 30' });
    box.appendChild(svg('circle', { cx: 15, cy: 15, r: 12.5 }));
    box.appendChild(svg('circle', { 'class': 'on', cx: 15, cy: 15, r: 12.5, pathLength: 100 }));
    if (kind_ === 'dl') box.appendChild(svg('path', { d: 'M15 9.6v9.4M11 15.4l4 4 4-4' }));
    return box;
  }

  /* The row's one press, before its arrow. A refused asking offers itself again, or nothing
     where trying again cannot help. */
  function press(row, s, w) {
    var why = refused[s.number];
    var offer = why && why.again !== undefined ? why.again && { act: 'again', text: 'Try again' } : w.press;
    var act = offer && offer.act;
    if (act === 'get' && !takes()) act = null;
    var button = row.querySelector('.tl-get, .ttl-link');
    if (button && button.getAttribute('data-act') !== act) {
      button.remove();
      button = null;
    }
    if (!act) return;
    if (!button) {
      button = act === 'downloads'
        // Every way to Downloads opens its panel over the page.
        ? el('a', 'ttl-link', el('span'), { href: '/?dl=1', 'data-dl-open': '', 'data-act': act })
        : el('button', 'btn btn--sm tl-get', el('span'), { type: 'button', 'data-act': act });
      if (act !== 'downloads') button.addEventListener('click', function () { pressed(s.number, act, button); });
      row.insertBefore(button, row.querySelector('.sl__chev'));
    }
    var busy = !!sending[s.number] || (!!sending.rest && act === 'get' && ofMany(s));
    text(button.querySelector('span'), offer.text);
    attr(button, 'aria-label', offer.text + ' ' + s.name);
    attr(button, 'aria-busy', busy ? 'true' : null);
    attr(button, 'aria-disabled', busy ? 'true' : null);
    spinner(button, busy);
  }

  function spinner(button, on) {
    var spin = button.querySelector('.btn-spinner');
    if (on && !spin) button.insertBefore(el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), button.firstChild);
    else if (!on && spin) spin.remove();
  }

  function pressed(n, act, button) {
    var s = byNumber(n);
    if (act === 'get') ask(n, [n], [s], button);
    else if (act === 'again') refused[n].again(button);
    else keep(s, button);
  }

  function keep(s, opener) {
    var engine = (page().facts() || {}).engine;
    var row = engine && engine.seasons.filter(function (one) { return one.number === s.number; })[0];
    if (row && row.id) window.MMWatch.admin.keepShow(row.id, page().data().title, null, s.number, opener);
  }

  /* Ask for the seasons of *list*; *numbers* is what is sent, null for the whole show. The page
     asks what it has to first, and draws the new state; what it refuses is said in the row. */
  function ask(key, numbers, list, from) {
    if (sending[key] || list.some(function (s) { return sending[s.number]; })) return;
    var mine = title;
    var held = typeof key === 'number' ? key : null;
    sending[key] = true;
    list.forEach(function (s) { delete refused[s.number]; });
    redraw();
    page().ask(numbers, from).then(function () {
      if (mine !== title) return;
      delete sending[key];
      redraw();
    }, function (err) {
      if (mine !== title) return;
      delete sending[key];
      // Of several at once, the first of them says why.
      refused[held === null ? list[0].number : held] = {
        text: (err && err.text) || 'Couldn’t ask for it.',
        again: err && err.final ? null : function (again) { ask(key, numbers, list, again); }
      };
      redraw();
    });
  }

  /* Why a switch or a look did nothing, said in the season's row; '' takes it back. */
  function fail(n, why) {
    if (why) refused[n] = { text: why };
    else delete refused[n];
    redraw();
  }

  /* ── Opening ── */

  function fold(box, s, on, stood, found) {
    var inner = box.firstChild;
    var panel = inner.firstChild;
    if ((on || closing[s.number]) && !panel) {
      panel = inner.appendChild(el('div', 'sl__in'));
      // Laid out shut first, for a press to ease it open.
      if (on && stood) void box.offsetHeight;
    }
    if (panel) {
      if (found) foundRow(panel, found);
      else if (on || closing[s.number]) episodes().draw(panel, s);
      else panel.remove();
    }
    box.classList.toggle('is-open', on);
    panel = inner.firstChild;
    if (panel) panel.inert = !on;
  }

  /* A season with nothing to open still shows the episode that was found in it. */
  function foundRow(panel, found) {
    var key = 'm' + found.episode;
    if (panel.querySelector('[data-k="' + key + '"]')) return;
    panel.textContent = '';
    panel.appendChild(el('ul', 'watch-episodes', el('li', 'ep-miss', [
      el('span', 'ep-miss__n', found.episode),
      el('span', 'ep-miss__t', [
        el('b', null, found.name || 'Episode ' + found.episode),
        el('small', null, (found.whole ? 'Episode ' + found.whole + ' · ' : '') + 'Not here')
      ])
    ], { 'data-k': key, tabindex: '-1' })));
  }

  function toggle(n) {
    if (opened[n]) {
      holdRoom();
      delete opened[n];
      closing[n] = true;
      setTimeout(function () {
        delete closing[n];
        redraw();
      }, FOLD_MS);
    } else {
      opened[n] = true;
      delete closing[n];
    }
    redraw();
  }

  /* What folds near the page's end would scroll the page back, and put an episode under the finger
     that is about to press again. So its room is kept at the end until it is scrolled out of sight. */
  function holdRoom() {
    var sheet = host.closest('.ttl__sheet');
    var page = sheet && sheet.closest('.ttl');
    if (!page || !(page.scrollHeight > page.clientHeight)) return;
    letRoomGo();
    var spacer = sheet.appendChild(el('div', '', null, { 'aria-hidden': 'true' }));
    spacer.style.height = host.offsetHeight + 'px';
    function trim() {
      var end = page.scrollHeight - spacer.offsetHeight;
      var need = Math.max(0, Math.ceil(page.scrollTop + page.clientHeight - end));
      if (need < spacer.offsetHeight) spacer.style.height = need + 'px';
      if (!need) letRoomGo();
    }
    var folded = setTimeout(function () {
      page.addEventListener('scroll', trim, { passive: true });
      trim();
    }, FOLD_MS + 40);
    letRoomGo = function () {
      clearTimeout(folded);
      page.removeEventListener('scroll', trim);
      spacer.remove();
      letRoomGo = function () {};
    };
  }

  /* ── A run of alike seasons ── */

  function runRow(first) {
    var head = el('button', 'sl__open', [el('span', 'gl'), el('span', 'sl__t', [el('b'), el('small')])], { type: 'button' });
    head.addEventListener('click', function () {
      if (runsOpen[first]) holdRoom();
      runsOpen[first] = !runsOpen[first];
      redraw();
    });
    var tiles = el('div', 'sl-tiles');
    tiles.addEventListener('keydown', arrows);
    return el('li', 'sl__s', [
      el('div', 'sl__row', [head, MM.dom.icon('i-chevron-down', 'sl__chev')]),
      el('div', 'sl-fold', el('div', null, el('div', 'sl__in', [tiles, el('ul', 'sl sl--in')])))
    ], { 'data-run': first });
  }

  function arrows(e) {
    var step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    var tiles = Array.prototype.slice.call(e.currentTarget.children);
    var to = step && tiles[tiles.indexOf(e.target) + step];
    if (!to) return;
    e.preventDefault();
    to.focus();
  }

  function paintRun(li, r) {
    var first = r[0].number;
    var on = !!runsOpen[first];
    var k = kind(r[0]).split('|')[0];
    var row = li.firstChild;
    var head = row.firstChild;
    var said = MM.title.words.run(r.map(function (s) { return s.now; }), page().now());
    var eps = r.reduce(function (n, s) { return n + size(s); }, 0);
    li.classList.toggle('is-open', on);
    row.classList.toggle('is-away', k === 'none' || k === 'evicted');
    attr(head, 'aria-expanded', String(on));
    mark(head, { mark: said.mark }, r[0]);
    text(head.querySelector('b'), 'Seasons ' + first + ' to ' + r[r.length - 1].number);
    text(head.querySelector('small'), said.text + (eps ? ' · ' + (eps === 1 ? '1 episode' : eps + ' episodes') : ''));
    var get = row.querySelector('.tl-get');
    // Not where the press over the list asks for these very seasons.
    var can = (k === 'none' || k === 'evicted') && takes() && others(all()).map(number).join() !== r.map(number).join();
    if (can && !get) {
      get = row.insertBefore(el('button', 'btn btn--sm tl-get', el('span'), { type: 'button' }), row.querySelector('.sl__chev'));
      get.addEventListener('click', function () {
        var run = runs(all()).filter(function (one) { return one[0].number === first; })[0];
        if (run) ask('run' + first, run.map(number), run, get);
      });
    } else if (!can && get) {
      get.remove();
      get = null;
    }
    if (get) {
      var busy = !!sending['run' + first];
      text(get.querySelector('span'), 'Get all ' + r.length);
      attr(get, 'aria-label', 'Get all ' + r.length + ', seasons ' + first + ' to ' + r[r.length - 1].number);
      attr(get, 'aria-busy', busy ? 'true' : null);
      attr(get, 'aria-disabled', busy ? 'true' : null);
      spinner(get, busy);
    }
    var box = row.nextSibling;
    var tiles = box.querySelector('.sl-tiles');
    var under = box.querySelector('.sl--in');
    var chosen = r.filter(function (s) { return s.number === picked[first]; })[0];
    // Shut, its tiles are nowhere: not drawn until it opens, and left to fold away.
    if (on) {
      keyed(tiles, r, function (s) { return 't' + s.number; }, function (s) {
        var tile = el('button', 'sl-tile', s.number, { type: 'button' });
        tile.addEventListener('click', function () { pick(first, s.number); });
        return tile;
      }, function (tile, s) {
        attr(tile, 'aria-pressed', String(s.number === picked[first]));
        attr(tile, 'aria-label', s.name + (s.own ? ', ' + s.own : ''));
      });
      keyed(under, chosen ? [chosen] : [], function (s) { return 's' + s.number; },
        function (s) { return el('li', 'sl__s', null, { id: 'sl-' + s.number }); }, paintSeason);
    }
    box.classList.toggle('is-open', on);
    box.firstChild.inert = !on;
  }

  function pick(first, n) {
    if (picked[first] === n) delete picked[first];
    else {
      picked[first] = n;
      opened[n] = true;
    }
    redraw();
  }

  /* ── Finding ── */

  function seek(value) {
    find = value;
    clearTimeout(searching);
    var q = value.trim();
    if (q.length >= 3 && !/^\d+$/.test(q)) {
      var mine = title;
      searching = setTimeout(function () {
        MM.api.get('/api/watch/title/' + encodeURIComponent(ref()) + '/find?q=' + encodeURIComponent(q)).then(function (got) {
          if (mine !== title || q !== find.trim()) return;
          names = { q: q, items: got.items };
          redraw();
        }, function () {
          if (mine !== title || q !== find.trim()) return;
          names = { q: q, items: [] };
          redraw();
        });
      }, SEARCH_MS);
    }
    redraw();
  }

  /* What is found, and whether the server is still to answer. A season is found by its number or
     name here, an episode by its number in the whole show; an episode's name is the server's. */
  function hits(list) {
    var q = find.trim().toLowerCase();
    var n = /^\d+$/.test(q) ? Number(q) : 0;
    var numbered = list.filter(function (s) { return s.number; });
    var found = numbered.filter(function (s) {
      return n ? s.number === n : (s.name + ' ' + s.own).toLowerCase().indexOf(q) >= 0;
    }).map(function (s) { return { season: s, episode: null }; });
    if (n) {
      var before = 0;
      numbered.forEach(function (s) {
        var count = size(s);
        if (n > before && n <= before + count) found.push({ season: s, episode: n - before, whole: n });
        before += count;
      });
    }
    var asked = !n && q.length >= 3;
    var answered = asked && names && names.q.toLowerCase() === q;
    if (answered) {
      names.items.forEach(function (e) {
        var s = numbered.filter(function (one) { return one.number === e.season; })[0];
        if (s) found.push({ season: s, episode: e.episode, name: e.title });
      });
    }
    found = found.slice(0, MOST_HITS);
    found.waiting = asked && !answered;
    return found;
  }

  function results(box, found) {
    var parts = !found ? [] : found.length ? ['list'] : found.waiting ? [] : ['none'];
    keyed(box, parts, String, function (p) {
      return p === 'list' ? el('ul', 'sl') : el('p', 'lg-none');
    }, function (node, p) {
      if (p === 'none') {
        text(node, 'Nothing called “' + find.trim() + '”.');
        return;
      }
      keyed(node, found, function (h) { return h.season.number + '-' + h.episode; }, function (h) {
        var button = el('button', 'sl__open', [el('span', 'gl'), el('span', 'sl__t', [el('b'), el('small')])], { type: 'button' });
        button.addEventListener('click', function () { jump(h.season.number, h.episode, h); });
        return el('li', 'sl__s', el('div', 'sl__row', [button, MM.dom.icon('i-chevron-right', 'sl__chev')]));
      }, function (li, h) {
        var head = li.firstChild.firstChild;
        var s = h.season;
        var at = s.name + ', episode ' + h.episode;
        mark(head, words(s), s);
        text(head.querySelector('b'), h.episode === null ? s.name + (s.own ? ' ' + s.own : '') : h.name || at);
        var under = size(s) === 1 ? '1 episode' : size(s) + ' episodes';
        if (h.episode !== null) under = h.whole ? 'Episode ' + h.whole : at;
        text(head.querySelector('small'), h.episode !== null && h.name && h.whole ? under + ' · ' + at : under);
      });
    });
  }

  /* Go to a season, or to an episode of it: its run unfolded, it opened, and it scrolled to. */
  function jump(n, episode, hit) {
    if (find) {
      find = '';
      var input = host.querySelector('.sl-find input');
      input.value = '';
    }
    var list = all();
    var run = list.filter(function (s) { return s.number; }).length > FIND_FROM && runs(list).filter(function (r) {
      return r.length > 1 && r.some(function (s) { return s.number === n; });
    })[0];
    if (run) {
      runsOpen[run[0].number] = true;
      picked[run[0].number] = n;
    }
    opened[n] = true;
    delete closing[n];
    sought = episode !== null && !openable(byNumber(n)) ? { season: n, episode: episode, name: hit.name, whole: hit.whole } : null;
    if (episode !== null) episodes().show(n, episode);
    redraw();
    var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    setTimeout(function () { reach(n, episode, calm, 20); }, calm ? 30 : FOLD_MS + 20);
  }

  /* The episode's row may still be on its way from the server: looked for a while. */
  function reach(n, episode, calm, tries) {
    var li = host.querySelector('#sl-' + n);
    if (!li) return;
    var row = episode === null ? null : li.querySelector('[data-k="h' + episode + '"], [data-k="m' + episode + '"]');
    if (episode !== null && !row && tries) {
      setTimeout(function () { reach(n, episode, calm, tries - 1); }, 100);
      return;
    }
    var to = row || li;
    to.scrollIntoView({ block: row ? 'center' : 'start', behavior: calm ? 'auto' : 'smooth' });
    // Its head, or an episode here: never a press that asks for something, which a second Enter would send.
    var control = row ? row.querySelector('a.watch-ep') || row : li.querySelector('.sl__open');
    if (!/^(A|BUTTON)$/.test(control.tagName)) control.setAttribute('tabindex', '-1');
    control.focus({ preventScroll: true });
    to.classList.add('is-found');
    setTimeout(function () { to.classList.remove('is-found'); }, 1400);
  }

  function redraw() {
    if (!host || title !== page().ref()) return;
    // A season asked for may leave its run, and another's Get come where its own was.
    var still = MM.dom.moving();
    draw(host);
    still();
  }

  /* The focus to *sel* in season *n*'s row, else to the row's head, or to that of the run it has
     folded into, where what had it has gone. */
  function focus(n, sel) {
    var li = host.querySelector('#sl-' + n);
    var to = li ? (sel && li.querySelector(sel)) || li.querySelector('.sl__open')
      : Array.prototype.filter.call(host.querySelectorAll('[data-run]'), function (run) {
        return Number(run.getAttribute('data-run')) <= n;
      }).map(function (run) { return run.querySelector('.sl__open'); }).pop();
    if (!to) return;
    // A row that opens nothing is no button, and takes the focus all the same.
    if (to.tagName === 'DIV' || to.tagName === 'LI') to.setAttribute('tabindex', '-1');
    to.focus({ preventScroll: true });
  }

  /* A mark changes what the seasons on show say. */
  document.addEventListener('mm:watch-marked', function (e) {
    var d = host && page().data();
    if (!d || e.detail.refs.indexOf(d.library_ref || page().ref()) < 0) return;
    episodes().stale();
    redraw();
  });

  MM.title.seasons = {
    draw: draw,
    /* What is open of the title on show; null where the seasons drawn last are another's. */
    kept: function () { return title === page().ref() ? { ref: title, opened: opened, runsOpen: runsOpen, picked: picked, episodes: episodes().kept() } : null; },
    comeBack: function (was) { back = was; },
    open: function (n) { if (host && byNumber(n)) jump(n, null); },
    ref: ref,
    here: here,
    redraw: redraw,
    fail: fail,
    focus: focus,
    keyed: keyed,
    text: text,
    attr: attr
  };
})();
