/* Title page: a show's seasons, one on the page at a time. Its bar names it, says how it stands and
 * holds its presses; under it stand its words, its episodes, and the seasons here before and after it.
 * The list of all of them opens under the bar's button, and finds a season or an episode by number or
 * name. On window.MM.title.seasons:
 *
 *   draw(host)   draws the section into *host*, and called again draws over it in place
 *   open(n)      shows season *n*, the page left where it is
 *
 * Reads MM.title.page and says what MM.title.words says. Needs title/episodes.js for a season's
 * episodes, title/sheet.js for the list and watch/core.js.
 */
(function () {
  'use strict';

  var MM = window.MM;
  MM.title = MM.title || {};

  var FIND_FROM = 12;   // a show of more seasons than this can be searched
  var MOST_HITS = 7;
  var SEARCH_MS = 200;
  var SVG = 'http://www.w3.org/2000/svg';
  var ICONS = { wait: 'i-clock-regular', room: 'i-hard-drive', look: 'i-magnifying-glass', lost: 'i-magnifying-glass' };
  var LIST = 'seasons'; // the sheet's view

  var host = null;
  var title = null;     // the title the state below is of
  var current = null;   // the number of the season on show
  var due = null;       // a season to bring to the bar once more when read, unless the page is scrolled first
  var back = null;      // what was on show of the title that a Back is about to draw
  var refused = {};     // why a press on a season did nothing, by number: { text, again }
  var sending = {};     // presses on their way, by season number or "rest"
  var find = '';
  var names = null;     // the server's episodes of that name: { q, items }
  var searching = null; // the timer before the next one is asked
  var menu = null;      // the node of the menu under "..."
  var byKey = false;    // whether its last item was pressed by keyboard

  function page() { return MM.title.page; }
  var el = MM.dom.el;
  function episodes() { return MM.title.episodes; }
  function sheet() { return MM.title.sheet; }
  function listed() { return !!sheet() && !!sheet().top() && sheet().top().id === LIST; }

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
  function numberedOf(list) { return list.filter(function (s) { return s.number; }); }

  function size(s) { return (s.now && (s.now.all || s.now.out)) || s.episode_count || 0; }

  /* Whether something of it can be watched: Plex lists it, though the downloader may have no file of it. */
  function here(s) { return !!s.key || !!s.now && s.now.have > 0; }

  /* What is known to have episodes shows them, here or not. */
  function openable(s) { return here(s) || size(s) > 0; }

  function words(s) {
    var now = page().now();
    if (s.now) return MM.title.words.season(episodes().stands(s), page().admin, now, s);
    // Before `now` is read, or of a season it does not know: what the title's answer holds.
    return { mark: s.key ? 'here' : 'off', pct: null, text: '', short: '', rest: '', over: '', press: null };
  }

  /* The season Play starts in. */
  function next(s) { return !!s.selected && !!page().data().play; }

  function first(list) {
    return list.filter(next)[0] || list.filter(here)[0] || list[0];
  }

  function watched(s) {
    var data = episodes().data(s.number);
    return !!(data ? data.watched : s.watched);
  }

  function leaving(s) { return !!s.now && s.now.refusal === 'leaving'; }

  function count(n) { return n === 1 ? '1 episode' : n + ' episodes'; }

  function yearOf(s) {
    var data = episodes().data(s.number);
    var year = (data && data.year) || s.year || (s.air_date || '').slice(0, 4);
    return year ? String(year) : '';
  }

  /* What of an admin's facts says about season *s*: its library row and whether it is kept. */
  function keptOf(s) {
    var facts = page().admin ? page().facts() : null;
    var row = facts ? episodes().cardRow(s.number) : null;
    var keep = (facts && facts.keep) || {};
    var library = !!(row && row.id) && here(s);
    var own = row && row.keep;
    var label = own && !/forever$/.test(own.label) && keep.state !== 'show_kept' ? own.label : 'Kept';
    return { row: row, library: library, kept: keep.state === 'show_kept' || !!own, label: label };
  }

  function reset() {
    title = page().ref();
    var was = back && back.ref === title ? back : {};
    current = was.current === undefined ? null : was.current;
    due = null;
    refused = {};
    sending = {};
    find = '';
    names = null;
    clearTimeout(searching);
    if (listed()) sheet().close();
    episodes().reset(was.episodes);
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
      // Built anew, the page may have been away a while: the season on show is read again.
      episodes().stale();
      section = host.appendChild(build());
    }
    watchScroll();
    var active = document.activeElement;
    var had = section.contains(active);
    // Of a press on one episode the focus stays with that episode: never on a press for more.
    var row = had && active.closest('.ep-miss');
    var after = had && active.closest('.sl-strip') ? '.sl-strip button' : row ? '[data-episode="' + row.getAttribute('data-episode') + '"]' : null;
    var s = list.filter(function (one) { return one.number === current; })[0];
    if (!s) {
      s = first(list);
      current = s.number;
    }
    var card = section.querySelector('.card');
    episodes().draw(card.firstChild, s, strip(s));
    card.hidden = !card.firstChild.firstChild || !card.firstChild.firstChild.firstChild;
    // After the card: the bar counts what the card may just have read.
    paintBar(section, s, list);
    steps(section.querySelector('.sl-step'), list, s);
    episodes().words(section.querySelector('.sh__about'), s);
    if (listed()) sheet().render();
    if (due === current && episodes().data(current)) {
      due = null;
      toBar(true);
    }
    if (had && (!host.contains(document.activeElement) || document.activeElement.closest('[hidden]'))) focus(s.number, after);
  }

  function build() {
    var facts = el('div', 'sh__facts');
    var bar = el('div', 'sa-bar', el('div', 'sh', [el('span', 'sh__name'), facts, el('span', 'sh__acts')]));
    var heading = el('h2', 'sr-only ttl__sec-title', 'Seasons');
    return el('section', 'tl-seasons', [
      heading, bar, el('div', 'sa-line'), el('div', 'sh__about'),
      el('div', 'card sl', el('div', 'sl__in')),
      el('div', 'sl-step')
    ]);
  }

  /* ── The bar ── */

  function paintBar(section, s, list) {
    var sh = section.querySelector('.sh');
    var lead = sh.firstChild;
    var many = list.length > 1;
    if ((lead.tagName === 'BUTTON') !== many) {
      var made = many ? pickButton() : el('span', 'sh__name', null, { tabindex: '-1' });
      lead.replaceWith(made);
      lead = made;
    }
    var of = numberedOf(list).length;
    if (many) {
      text(lead.firstChild.firstChild, s.name);
      text(lead.firstChild.lastChild, s.number && of > 1 ? ' of ' + of : '');
      attr(lead, 'aria-expanded', String(listed()));
    } else text(lead, s.name);
    paintFacts(sh.querySelector('.sh__facts'), s, !many);
    paintFacts(section.querySelector('.sa-line'), s, !many);
    paintActs(sh.querySelector('.sh__acts'), s);
    stuck();
  }

  function pickButton() {
    var b = el('button', 'sa-pick', [el('span', null, [el('span'), el('i')]), MM.dom.icon('i-chevron-down')],{ type: 'button', 'aria-haspopup': 'dialog', 'aria-expanded': 'false' });
    b.addEventListener('click', function () { openList(b); });
    return b;
  }

  /* The name of its own that season *s* has, less what is on the page already. */
  function ownName(s) {
    var own = s.number ? s.own.replace(new RegExp('^' + s.name + '(?![0-9])[\\s:.,–—-]*', 'i'), '') : s.own;
    return own.toLowerCase() === String(page().data().title).toLowerCase() ? '' : own;
  }

  function paintFacts(box, s, alone) {
    var data = episodes().data(s.number);
    var said = [];
    // One season alone has no list to name it in.
    if (alone && ownName(s)) said.push(ownName(s));
    if (yearOf(s)) said.push(yearOf(s));
    var n = size(s) || (data && data.episode_count);
    if (n) said.push(count(n));
    var held = (data && data.episodes) || [];
    var seen = held.filter(function (e) { return e.watched; }).length;
    if (seen && seen < n) said.push(seen + ' watched');
    var w = words(s);
    var items = [{ k: 'text', text: said.join(' · ') }];
    if (s.now && (w.mark !== 'here' || leaving(s))) items.push({ k: 'state', w: w });
    var keep = keptOf(s);
    if (keep.library && keep.kept) items.push({ k: 'kept', label: keep.label });
    keyed(box, items, function (i) { return i.k; }, function (i) {
      if (i.k === 'text') return el('span');
      if (i.k === 'state') return el('span', 'sw');
      var b = el('button', 'kept', [MM.dom.icon('i-lock'), el('span')], { type: 'button', 'aria-haspopup': 'dialog' });
      b.addEventListener('click', function () { episodes().keep(byNumber(current), b); });
      return b;
    }, function (node, i) {
      if (i.k === 'text') text(node, i.text);
      else if (i.k === 'state') paintState(node, i.w, s, false);
      else text(node.lastChild, i.label);
    });
  }

  function paintActs(box, s) {
    var data = episodes().data(s.number);
    var key = data ? data.key : s.key;
    var held = data ? (data.episodes || []).length : 0;
    var all_ = (data && data.episode_count) || held || size(s);
    var mark = here(s) && key ? window.MMWatch.core.markOf({ mark_kind: 'season', mark_key: key }) : null;
    var seen = data ? data.watched : s.watched;
    var items = [];
    var press = words(s).press;
    if (press && press.act === 'anew') items.push({ k: 'anew' });
    if (mark && all_) items.push({ k: 'mark' + mark, mark: mark, watched: !!seen, count: all_ });
    var keep = keptOf(s);
    // A season's languages, as its Keep and Delete, are an admin's: a viewer's menu would be empty.
    if (keep.library || (page().admin && held)) items.push({ k: 'more' });
    keyed(box, items, function (i) { return i.k; }, function (i) {
      if (i.k === 'anew') {
        var anew = pressButton('mk mk-season sa-anew', 'anew', s);
        anew.insertBefore(el('span', 'mk-season__ico', MM.dom.icon('i-download')), anew.firstChild);
        anew.lastChild.classList.add('mk-season__off');
        return anew;
      }
      if (i.k === 'more') {
        ensureMenu();
        return el('button', 'ep-more sa-more', MM.dom.icon('i-ellipsis'), { type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false' });
      }
      var b = window.MMWatch.core.markWords(i.mark, i.watched, s.name, i.count);
      b.setAttribute('data-mark-ref', page().data().library_ref);
      return b;
    }, function (node, i) {
      if (i.k === 'anew') paintPress(node, s, 'anew', press.text);
      else if (i.k === 'more') {
        attr(node, 'aria-label', 'More for ' + s.name);
        attr(node, 'aria-busy', episodes().removing(s.number) ? 'true' : null);
      } else if (node.getAttribute('aria-busy') !== 'true') {
        // A mark whose change is still on its way already shows what it will be.
        attr(node, 'aria-pressed', i.watched ? 'true' : 'false');
      }
    });
  }

  /* ── The menu under "..." ── */

  function ensureMenu() {
    var keep = window.MMWatch.keep;
    if (!keep || !keep.menu) return;
    var page_ = host.closest('.ttl') || document.body;
    if (menu) {
      if (!page_.contains(menu)) page_.appendChild(menu);
      return;
    }
    menu = page_.appendChild(el('div', 'watch-keep-menu watch-more-menu sa-menu', null, { role: 'menu' }));
    menu.hidden = true;
    menu.addEventListener('click', function (e) { byKey = e.detail === 0; });
    keep.menu(menu, { trigger: '.sa-more', fill: fillMenu, choose: choose, spare: window.MMWatch.core.spareFocus });
  }

  function item(act, icon, label, busy) {
    var b = el('button', 'watch-keep-menu__item' + (act === 'delete' ? ' is-danger' : ''),
      [busy ? el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }) : MM.dom.icon(icon), label],
      { type: 'button', role: 'menuitem', tabindex: '-1', 'data-sa': act });
    if (busy) b.setAttribute('aria-disabled', 'true');
    return b;
  }

  function fillMenu(trigger) {
    var s = byNumber(current);
    var keep = keptOf(s);
    var data = episodes().data(s.number);
    menu.textContent = '';
    // Its right edge stands in line with the button's.
    menu.style.setProperty('--sa-right', document.documentElement.clientWidth - trigger.getBoundingClientRect().right + 'px');
    if (keep.library) menu.appendChild(item('keep', 'i-lock', keep.kept ? 'Change how long it’s kept' : 'Keep ' + s.name));
    if (page().admin && data && (data.episodes || []).length) menu.appendChild(item('langs', 'i-captions', 'Languages and subtitles'));
    if (keep.library) {
      if (menu.firstChild) menu.appendChild(el('span', 'sa-menu__line', null, { role: 'separator' }));
      var sent = episodes().removing(s.number);
      menu.appendChild(item('delete', 'i-trash-can', sent === 'asking' ? 'Asking…' : sent ? 'Deleting…' : 'Delete ' + s.name, !!sent));
    }
  }

  function choose(trigger, chosen) {
    if (chosen.getAttribute('aria-disabled') === 'true') return;
    var act = chosen.getAttribute('data-sa');
    var s = byNumber(current);
    if (act === 'keep') episodes().keep(s, trigger);
    else if (act === 'delete') episodes().remove(s, trigger);
    else episodes().languages(s, trigger, byKey);
  }

  /* ── How a season stands ── */

  function svg(tag, attrs) {
    var node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    return node;
  }

  function ring(cls) {
    var box = svg('svg', { 'class': 'pie ' + cls, viewBox: '0 0 20 20', 'aria-hidden': 'true' });
    box.appendChild(svg('circle', { 'class': 'pie__track', cx: 10, cy: 10, r: 8 }));
    if (cls !== 'is-none') box.appendChild(svg('circle', { 'class': 'pie__on', cx: 10, cy: 10, r: 8, pathLength: 100 }));
    return box;
  }

  /* The mark and words of *w* into *node*; *list* for a row, which says "Watched" and "Next up". */
  function paintState(node, w, s, list) {
    var kind = '';
    var said = w.short;
    if (list && next(s) && w.mark !== 'away') {
      kind = 'next';
      said = 'Next up';
    } else if (leaving(s)) kind = 'i-clock-regular';
    else if (w.mark === 'here') {
      kind = list && watched(s) ? 'i-check' : '';
      said = kind ? 'Watched' : '';
    } else if (s.now) {
      if (w.mark === 'part' || w.mark === 'dl') kind = w.mark;
      else if (w.mark === 'off') kind = s.now.status === 'not_out' ? 'i-clock-regular' : 'none';
      else kind = ICONS[w.mark] || '';
    } else said = '';
    var cls = 'sw' + (kind === 'next' ? ' sw--next' : kind === 'i-check' ? ' sw--watched' : w.mark === 'off' && !leaving(s) && kind ? ' sw--off' : '');
    attr(node, 'class', cls);
    if (node.getAttribute('data-mark') !== kind) {
      node.textContent = '';
      if (kind === 'part' || kind === 'dl') node.appendChild(ring('is-' + kind));
      else if (kind === 'none') node.appendChild(ring('is-none'));
      else if (kind && kind !== 'next') node.appendChild(MM.dom.icon(kind));
      node.appendChild(el('span'));
      node.setAttribute('data-mark', kind);
    }
    if (kind === 'part' || kind === 'dl') node.firstChild.childNodes[1].style.strokeDashoffset = (100 - (w.pct || 0)).toFixed(1);
    text(node.lastChild, said);
    node.hidden = !said;
  }

  /* ── A season's one press ── */

  /* A refused asking offers itself again, or nothing where trying again cannot help. */
  function offerOf(s, w) {
    var why = refused[s.number];
    var offer = why && why.again !== undefined ? why.again && { act: 'again', text: 'Try again' } : w.press;
    if (!offer || (offer.act === 'get' && !takes())) return null;
    return offer;
  }

  function busyFor(s, act) {
    return !!sending[s.number] || episodes().sending(s.number) || (!!sending.rest && act === 'get' && ofMany(s));
  }

  function spinner(button, on) {
    var spin = button.querySelector('.btn-spinner');
    if (on && !spin) button.insertBefore(el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), button.firstChild);
    else if (!on && spin) spin.remove();
  }

  function paintPress(button, s, act, said) {
    var busy = busyFor(s, act);
    text(button.querySelector('.sl-press__t'), said);
    var named = act === 'anew' ? 'Get ' + s.name + ' again' : said.indexOf(s.name) < 0 ? said + ' ' + s.name : said;
    attr(button, 'aria-label', named);
    attr(button, 'aria-busy', busy ? 'true' : null);
    attr(button, 'aria-disabled', busy ? 'true' : null);
    spinner(button, busy);
  }

  function pressButton(cls, act, s) {
    var button = el('button', cls, el('span', 'sl-press__t'), { type: 'button', 'data-act': act });
    var n = s.number;
    button.addEventListener('click', function () { pressed(n, button.getAttribute('data-act'), button); });
    return button;
  }

  /* What stands over the episodes of a season not wholly here; null where nothing does. */
  function strip(s) {
    var w = words(s);
    var why = refused[s.number];
    if (!why && (!s.now || (w.mark === 'here' && !leaving(s)) || w.mark === 'away')) return null;
    var offer = offerOf(s, w);
    // Got again, its episodes are all still listed: only a Cancel is to stand over them.
    if (!why && MM.title.words.gone(s.now) && !(offer && offer.act === 'cancel')) return null;
    var said = why ? why.text : w.over;
    var label = offer && offer.text;
    var cls = 'btn btn--sm tl-get';
    if (offer && offer.act === 'get' && s.now.status === 'partly_held') label = 'Get the rest';
    else if (offer && offer.act === 'get' && offer.text === 'Get') {
      label = 'Get ' + s.name;
      cls = 'btn btn--sm btn--primary';
    } else if (offer && offer.act === 'cancel') cls = 'btn btn--sm btn--ghost';
    if (!said && !offer) return null;
    return function (node) {
      var words_ = node.firstChild || node.appendChild(el('p', 'sl-strip__t'));
      text(words_, said);
      words_.classList.toggle('tl-err', !!why);
      attr(words_, 'role', why ? 'alert' : null);
      var button = node.querySelector('button');
      if (button && (!offer || button.getAttribute('data-act') !== offer.act)) {
        button.remove();
        button = null;
      }
      if (!offer) return;
      button = button || node.appendChild(pressButton(cls, offer.act, s));
      paintPress(button, s, offer.act, label);
    };
  }

  function pressed(n, act, button) {
    var s = byNumber(n);
    if (act === 'cancel') episodes().fetch(s, false);
    // One of which some is asked for already is no new request: its other episodes are switched on.
    else if (act === 'get' && !s.now.askable) episodes().fetch(s, true);
    else if (act === 'get') ask(n, [n], [s], button);
    else if (act === 'again') refused[n].again(button);
    else if (act === 'anew') anew(n, s.now.again);
    else episodes().keep(s, button);
  }

  /* Gets again what of season *n* can't be played for now. */
  function anew(n, again) {
    if (sending[n]) return;
    var mine = sending;
    sending[n] = true;
    delete refused[n];
    MM.title.go.again(page(), again).then(function () {
      if (mine !== sending) return;
      delete sending[n];
      draw(host);
    }, function (why) {
      if (mine !== sending) return;
      delete sending[n];
      refused[n] = { text: why.text, again: why.final ? null : function () { anew(n, again); } };
      draw(host);
    });
    draw(host);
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
    var all_ = nothing(list) && !list.some(function (s) { return s.now && s.now.refusal === 'removed'; });
    var half = can.some(function (s) { return s.now.status === 'partly_held'; });
    text(button, half ? 'Get the rest' : (all_ ? 'Get all ' : 'Get the other ') + can.length + ' seasons');
    attr(button, 'aria-disabled', sending.rest ? 'true' : null);
  }

  function askRest(button) {
    var list = askable(all()).filter(ofMany);
    var d = page().data();
    var now = page().now();
    // A show of which nothing is here or asked for, and not followed yet, is asked for whole.
    var whole = !now.tracked && !d.in_library && all().every(function (s) { return !s.now || (!s.now.asked && !s.now.have); });
    ask('rest', whole ? null : list.map(number), list, button);
  }

  /* Ask for the seasons of *list*; *numbers* is what is sent, null for the whole show. The page
     asks what it has to first, and draws the new state; what it refuses is said by the season. */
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

  /* Why a switch or a look did nothing, said by the season; '' takes it back. */
  function fail(n, why) {
    if (why) refused[n] = { text: why };
    else delete refused[n];
    redraw();
  }

  /* ── Changing season ── */

  /* Season *n* in the place of the one on show. */
  function change(n) {
    if (n === current) return;
    current = n;
    episodes().unfold(n);
    redraw();
  }

  /* The page to where the bar just sticks; unless *always*, only back to there. Says whether it
     had to move. */
  function toBar(always, glide) {
    var scroller = host.closest('.ttl');
    var section = host.querySelector('.tl-seasons');
    if (!scroller || !section || !scroller.scrollTo) return;
    var by = section.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
    if (by < 0 || (always && by > 0)) {
      scroller.scrollTo({ top: scroller.scrollTop + by, behavior: glide && !window.MMWatch.core.reduceMotion() ? 'smooth' : 'auto' });
      return true;
    }
    return false;
  }

  function show(n, always) {
    change(n);
    var read = !!episodes().data(n);
    // What stands above may still move until the season is read: then it is brought there again.
    // No glide until then: WebKit drops one still under way when asked for another, and both are lost.
    due = toBar(always, read) && !read ? n : null;
    focus(n);
  }

  /* Whether the bar is stuck at the top, where it gets its line and clears Close. */
  function stuck() {
    var scroller = host && host.closest('.ttl');
    var bar = host && host.querySelector('.sa-bar');
    if (!scroller || !bar) return;
    // WebKit scrolls to whole pixels only, so at rest the bar may stand up to one short.
    bar.classList.toggle('is-stuck', bar.getBoundingClientRect().top <= scroller.getBoundingClientRect().top + 1);
  }

  function watchScroll() {
    var scroller = host.closest('.ttl');
    if (!scroller || scroller.saWatched) return;
    scroller.saWatched = true;
    scroller.addEventListener('scroll', stuck, { passive: true });
    // Whoever takes hold of the page is left where they go.
    ['wheel', 'touchstart', 'pointerdown', 'keydown'].forEach(function (type) {
      scroller.addEventListener(type, function () { due = null; }, { passive: true });
    });
    if (window.addEventListener) window.addEventListener('resize', stuck);
  }

  function steps(box, list, s) {
    var at = list.map(number).indexOf(s.number);
    var found = [
      { k: 'prev', s: list.slice(0, at).reverse().filter(here)[0] },
      { k: 'next', s: list.slice(at + 1).filter(here)[0] }
    ].filter(function (one) { return one.s; });
    keyed(box, found, function (one) { return one.k; }, function (one) {
      var back_ = one.k === 'prev';
      var label = el('span');
      var icon = MM.dom.icon(back_ ? 'i-chevron-left' : 'i-chevron-right');
      var b = el('button', 'sl-step__b sl-step__b--' + one.k, back_ ? [icon, label] : [label, icon], { type: 'button' });
      b.addEventListener('click', function () { show(Number(b.getAttribute('data-n')), true); });
      return b;
    }, function (b, one) {
      attr(b, 'data-n', String(one.s.number));
      text(b.querySelector('span'), one.s.name);
    });
    box.hidden = !found.length;
  }

  /* ── The list ── */

  function manyOf(list) { return numberedOf(list).length > FIND_FROM; }

  function openList(button) {
    find = '';
    names = null;
    sheet().show({
      id: LIST,
      quiet: true,
      wide: 440,
      title: function () { return 'Seasons'; },
      paint: paintList,
      closed: function () {
        find = '';
        names = null;
        clearTimeout(searching);
        button.setAttribute('aria-expanded', 'false');
      }
    }, button);
    if (!listed()) return;
    button.setAttribute('aria-expanded', 'true');
    var rows = document.querySelector('.sa-rows');
    var on = rows && rows.querySelector('.sr.is-current');
    if (on) rows.scrollTop = on.offsetTop - (rows.clientHeight - on.offsetHeight) / 2;
  }

  function paintList(pane) {
    pane.classList.add('sa-list');
    if (!pane.saKeys) {
      pane.saKeys = true;
      pane.addEventListener('keydown', function (e) { listKey(pane, e); });
    }
    var list = all();
    var numbered = numberedOf(list);
    var many = manyOf(list);
    var found = many && find.trim() ? hits(list) : null;
    var active = document.activeElement;
    var had = pane.contains(active);
    var row = had && active.closest('.sr');
    var key = row && row.getAttribute('data-k');
    var foot = many || others(list).length;
    var parts = [many && 'find', 'rows', foot && 'foot'].filter(Boolean);
    keyed(pane, parts, String, function (p) {
      if (p === 'find') return findBox();
      if (p === 'rows') return el('div', 'sa-rows', [el('div', 'sl-found', null, { role: 'region', 'aria-live': 'polite', 'aria-label': 'Found' }), el('ul', 'sa-all')]);
      var others_ = el('button', 'btn btn--sm btn--ghost tl-rest', null, { type: 'button' });
      others_.addEventListener('click', function () { askRest(others_); });
      return el('div', 'sa-foot', [el('p', 'sl-sum'), others_]);
    }, function (node, p) {
      if (p === 'find') {
        node.classList.toggle('has-q', !!find);
        var input = node.querySelector('input');
        if (input.value !== find) input.value = find;
      } else if (p === 'rows') {
        results(node.firstChild, found);
        var ul = node.lastChild;
        ul.hidden = !!found;
        if (!found) keyed(ul, list, function (s) { return 's' + s.number; }, seasonRow, paintRow);
      } else {
        var whole = numbered.filter(function (s) { return s.now && s.now.status === 'held'; }).length;
        node.firstChild.hidden = !many;
        text(node.firstChild, many ? whole + ' of ' + numbered.length + ' seasons here' : '');
        rest(node.lastChild, list);
      }
    });
    var on = pane.querySelector('.sr.is-current .sr__go') || pane.querySelector('.sr__go');
    var field = !window.matchMedia('(pointer: coarse)').matches && pane.querySelector('input');
    var lead = field || on;
    pane.querySelectorAll('[data-modal-focus]').forEach(function (n) { if (n !== lead) n.removeAttribute('data-modal-focus'); });
    if (lead) lead.setAttribute('data-modal-focus', '');
    // A press that took its own button away leaves the focus in the list.
    if (had && (!pane.contains(document.activeElement) || document.activeElement.closest('[hidden]'))) {
      var again = key && MM.dom.findByAttr(pane, 'data-k', key);
      var to = (again && again.querySelector('.sr__go')) || on;
      if (to) to.focus({ preventScroll: true });
    }
  }

  function findBox() {
    var input = el('input', null, null, { type: 'search', placeholder: 'Season or episode', autocomplete: 'off', spellcheck: 'false', 'aria-label': 'Find a season or an episode by number or name' });
    var clear = el('button', 'hx-x', MM.dom.icon('i-xmark'), { type: 'button', 'aria-label': 'Clear' });
    input.addEventListener('input', function () { seek(input.value); });
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || !input.value) return;
      // Escape empties the field, and only an empty one lets it close the list.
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
    return el('div', 'hx-search sl-find', [MM.dom.icon('i-magnifying-glass'), input, clear]);
  }

  /* Up and down go through the rows, from the field to the season on show; Enter in the field
     takes the first hit. */
  function listKey(pane, e) {
    var gos = Array.prototype.filter.call(pane.querySelectorAll('.sr__go'), function (b) { return !b.closest('[hidden]'); });
    var field = e.target.tagName === 'INPUT';
    if (e.key === 'Enter' && field) {
      e.preventDefault();
      if (find && gos[0]) gos[0].click();
      return;
    }
    var step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step || !gos.length) return;
    e.preventDefault();
    var at = gos.indexOf(e.target);
    var on = gos.filter(function (b) { return b.getAttribute('aria-current') === 'true'; })[0] || gos[0];
    var to = at < 0 ? on : gos[Math.max(0, Math.min(gos.length - 1, at + step))];
    to.focus();
  }

  function seasonRow(s) {
    var go = el('button', 'sr__go', el('span', 'sr__t', [el('b'), el('small'), el('small', 'sr__rest')]), { type: 'button' });
    var n = s.number;
    go.addEventListener('click', function () {
      sheet().close();
      show(n, false);
    });
    return el('li', 'sr', [go, el('span', 'sr__end', [el('span', 'sw'), el('span', 'sw')])]);
  }

  function paintRow(li, s) {
    var w = words(s);
    var why = refused[s.number];
    var go = li.firstChild;
    var on = s.number === current;
    li.classList.toggle('is-current', on);
    li.classList.toggle('is-away', w.mark === 'off');
    attr(go, 'aria-current', on ? 'true' : null);
    var name = go.querySelector('b');
    var said = s.name + (s.own ? ' ' + s.own : '');
    if (name.textContent !== said) {
      name.textContent = s.name;
      if (s.own) name.append(' ', el('i', null, s.own));
    }
    var small = go.querySelector('small');
    text(small, [yearOf(s), size(s) ? count(size(s)) : ''].filter(Boolean).join(' · '));
    // What can't be played just now is too long to stand beside the name and the press.
    var away = w.mark === 'away';
    var under = away ? w.short : next(s) && w.mark === 'part' ? [w.short, w.rest].filter(Boolean).join(' · ') : w.rest;
    text(small.nextSibling, under);

    var end = li.childNodes[1];
    var keep = keptOf(s);
    var lock = end.firstChild;
    if (!lock.firstChild) {
      lock.appendChild(MM.dom.icon('i-lock'));
      lock.appendChild(el('span', null, 'Kept'));
    }
    lock.hidden = !(keep.library && keep.kept);
    paintState(end.childNodes[1], away ? { mark: w.mark, short: '' } : w, s, true);

    var offer = offerOf(s, w);
    // A partly here season's Get stands over its episodes.
    if (offer && offer.act === 'get' && s.now && s.now.status === 'partly_held') offer = null;
    var button = li.querySelector('.tl-get');
    if (button && (!offer || button.getAttribute('data-act') !== offer.act)) {
      button.remove();
      button = null;
    }
    if (offer) {
      button = button || li.appendChild(pressButton('btn btn--sm tl-get' + (offer.act === 'cancel' ? ' btn--ghost' : ''), offer.act, s));
      paintPress(button, s, offer.act, offer.text);
    }
    var err = li.querySelector('.tl-err');
    if (why) {
      err = err || li.appendChild(el('p', 'tl-err', null, { role: 'alert' }));
      text(err, why.text);
    } else if (err) err.remove();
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
          repaint();
        }, function () {
          if (mine !== title || q !== find.trim()) return;
          names = { q: q, items: [] };
          repaint();
        });
      }, SEARCH_MS);
    }
    repaint();
  }

  function repaint() { if (listed()) sheet().render(); }

  /* What is found, and whether the server is still to answer. A season is found by its number or
     name here, an episode by its number in the whole show; an episode's name is the server's. */
  function hits(list) {
    var q = find.trim().toLowerCase();
    var n = /^\d+$/.test(q) ? Number(q) : 0;
    var numbered = numberedOf(list);
    var found = numbered.filter(function (s) {
      return n ? s.number === n : (s.name + ' ' + s.own).toLowerCase().indexOf(q) >= 0;
    }).map(function (s) { return { season: s, episode: null }; });
    if (n) {
      var before = 0;
      numbered.forEach(function (s) {
        var many = size(s);
        if (n > before && n <= before + many) found.push({ season: s, episode: n - before, whole: n });
        before += many;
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
      return p === 'list' ? el('ul') : el('p', 'lg-none');
    }, function (node, p) {
      if (p === 'none') {
        text(node, 'Nothing called “' + find.trim() + '”.');
        return;
      }
      keyed(node, found, function (h) { return h.season.number + '-' + h.episode; }, function (h) {
        var go = el('button', 'sr__go', el('span', 'sr__t', [el('b'), el('small')]), { type: 'button' });
        go.addEventListener('click', function () { jump(h.season.number, h.episode); });
        return el('li', 'sr', go);
      }, function (li, h) {
        var go = li.firstChild;
        var s = h.season;
        var at = s.name + ', episode ' + h.episode;
        text(go.querySelector('b'), h.episode === null ? s.name + (s.own ? ' ' + s.own : '') : h.name || at);
        var under = count(size(s));
        if (h.episode !== null) under = h.whole ? 'Episode ' + h.whole : at;
        text(go.querySelector('small'), h.episode !== null && h.name && h.whole ? under + ' · ' + at : under);
      });
    });
  }

  /* Go to what was found: a season, or an episode of it, its season shown and it scrolled to. */
  function jump(n, episode) {
    sheet().close();
    if (episode === null) {
      show(n, false);
      return;
    }
    change(n);
    // The page is to stand at the episode, not at the bar.
    due = null;
    episodes().show(n, episode);
    redraw();
    var calm = window.MMWatch.core.reduceMotion();
    setTimeout(function () { reach(episode, calm, 20); }, 30);
  }

  /* The episode's row may still be on its way from the server: looked for a while. */
  function reach(episode, calm, tries) {
    var row = host.querySelector('[data-k="h' + episode + '"], [data-k="m' + episode + '"]');
    if (!row) {
      if (tries) setTimeout(function () { reach(episode, calm, tries - 1); }, 100);
      return;
    }
    row.scrollIntoView({ block: 'center', behavior: calm ? 'auto' : 'smooth' });
    // The episode here: never a press that asks for something, which a second Enter would send.
    var control = row.querySelector('a.watch-ep') || row;
    if (!/^(A|BUTTON)$/.test(control.tagName)) control.setAttribute('tabindex', '-1');
    control.focus({ preventScroll: true });
    row.classList.add('is-found');
    setTimeout(function () { row.classList.remove('is-found'); }, 1400);
  }

  function redraw() {
    if (!host || title !== page().ref()) return;
    draw(host);
  }

  /* The focus to *sel* in the section, else to the season's button, or its name. */
  function focus(n, sel) {
    var to = (sel && host.querySelector(sel)) || host.querySelector('.sa-pick') || host.querySelector('.sh__name');
    if (!to) return;
    // A row that opens nothing is no button, and takes the focus all the same.
    if (to.tagName === 'DIV' || to.tagName === 'LI') to.setAttribute('tabindex', '-1');
    to.focus({ preventScroll: true });
  }

  /* A mark changes what the season on show says. */
  document.addEventListener('mm:watch-marked', function (e) {
    var d = host && page().data();
    if (!d || e.detail.refs.indexOf(d.library_ref || page().ref()) < 0) return;
    episodes().stale();
    redraw();
  });

  MM.title.seasons = {
    draw: draw,
    /* What is on show of the title; null where the seasons drawn last are another's. */
    kept: function () { return title === page().ref() ? { ref: title, current: current, episodes: episodes().kept() } : null; },
    comeBack: function (was) { back = was; },
    open: function (n) {
      if (!host || !byNumber(n)) return;
      change(n);
      focus(n);
    },
    ref: ref,
    here: here,
    openable: openable,
    redraw: redraw,
    fail: fail,
    focus: focus,
    keyed: keyed,
    text: text,
    attr: attr
  };
})();
