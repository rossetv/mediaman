/* Watch page: the row of what the person asked to download and has not watched,
 * under the lead. A title still to come has its poster grey, filling with colour
 * from its foot as it arrives, and one that can be played has its Play button on
 * the poster. The row's own answer says which titles are in it; the header's
 * strip (downloading.js) says how far each has come, so this asks nothing on a
 * timer. It loads after the page, follows what is watched, asked for or arrives
 * while the page is open, and is not there when it has nothing to show. What
 * stands in Continue watching is not repeated in it.
 * Needs downloading.js, downloads/say.js, watch/core.js, watch/address.js, watch/keep.js, watch/marks.js,
 * watch/search.js, watch/grid.js, watch/expand.js and watch/browse.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var el = core.el;
  var icon = window.MM.dom.icon;
  var toArray = core.toArray;

  var ASKED_URL = '/api/watch/asked';
  var ID = 'asked';
  var TITLE = 'You asked for';
  var ROW_MAX = 20; // the rest are in the grid
  var NEW_DAYS = 14;
  var DAY_MS = 86400000;
  // By what say.js calls it: what the title's own page does, short.
  var SHORT = { 'Looking for a copy': 'Looking' };
  var AGAIN_MS = 5000; // at least, from one asking to the next
  var SWEEP_MS = 1400; // past the arrival's animations
  var FILL_MS = 750; // past the colour's run to the top
  var SETTLE_MS = 900; // a card just marked shows its mark before it goes
  // What a card asked for may change without being drawn anew.
  var LIVE = ['state', 'download_state', 'download_pct', 'started', 'arrived_at', 'ready_note', 'release_date', 'play', 'says'];
  var anchor = core.byId('watch-asked');

  var section = null;
  var known = []; // what the server last said
  var items = []; // as they are shown
  var own = {}; // the strip's own titles, by key
  var outage = null;
  var setup = ''; // why nothing is searched for yet
  var heardOf = null; // which of the strip's titles there were, and which were ready
  var there = {}; // whether each card on the row was ready when last drawn
  var due = null; // the timer of an asking that something called for
  var dueOwn = false; // what called for it is the person's own doing
  var again = null; // the same, come due while one was on its way: { own }
  var askedAt = 0;
  var asking = null;

  /* ── What a card says ── */

  function midnight(date) { return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime(); }

  /* Days since *item* came, by the person's own calendar; null when long ago, unknown or begun since. */
  function daysHere(item) {
    var at = new Date(item.arrived_at || NaN);
    if (item.state !== 'ready' || item.started || isNaN(at.getTime())) return null;
    var days = Math.max(0, Math.round((midnight(new Date(Date.now())) - midnight(at)) / DAY_MS));
    return days < NEW_DAYS ? days : null;
  }

  /* How the title stands: what the strip last said of it, else what the row's own answer did. */
  function view(item) {
    var live = own[item.key];
    var v = { kind: item.kind === 'movie' ? 'film' : 'show', state: item.state, fill: 0, day: item.release_date, setup: setup };
    if (live) {
      ['state', 'group', 'told', 'stuck', 'sought', 'percent', 'minutes', 'ready', 'of', 'several', 'looking', 'play'].forEach(function (name) { v[name] = live[name]; });
      v.fill = live.fill || 0;
      v.day = live.day || item.release_date;
      // The strip offers only what just came; what is there plays without that.
      v.play = v.play || item.play;
    } else if (item.state === 'ready') {
      v.fill = 100;
      v.play = item.play;
    } else if (item.state === 'arriving') {
      v.state = 'ready';
      v.arriving = true;
      v.fill = 100;
    } else if (item.state === 'downloading' && (item.download_state || 'downloading') === 'downloading') {
      v.percent = item.download_pct;
      v.fill = item.download_pct || 0;
    } else if (item.state === 'downloading' && item.download_state !== 'queued') {
      v.state = item.download_state;
    } else if (item.state !== 'coming') {
      v.state = 'queued';
      v.unsure = true; // waiting its turn or still looked for
    }
    return v;
  }

  function isThere(v) { return v.state === 'ready' && !v.arriving; }

  /* The server's note of what is there is a sentence, and a card has room for its count alone. */
  function short(note) {
    var here = /^(\d+ of \d+) episodes? (?:is|are) ready/.exec(note);
    return here ? here[1] + ' ready' : note.replace(/^(\d+) episodes? (?:is|are) still missing.*/, '$1 still missing');
  }

  /* [what it says, whether with the dot of one just arrived, what is read out where that is more] */
  function says(item, v) {
    if (isThere(v)) {
      if (item.state !== 'ready') return ['Ready to watch'];
      // Only some episodes are coming: how many are here says more than when they came.
      if (item.ready_note) return [short(item.ready_note), false, item.ready_note];
      var days = daysHere(item);
      if (days !== null) return ['Arrived ' + (days === 0 ? 'today' : days === 1 ? 'yesterday' : days + ' days ago'), true];
      return [item.started ? 'Started' : 'Ready to watch'];
    }
    // Of several seasons coming, one's count would pass for the show's.
    if (v.play) return [v.several ? 'Some ready' : v.ready > 0 && v.ready < v.of ? v.ready + ' of ' + v.of + ' ready' : 'Ready to watch'];
    // The strip does not list it: the row's own answer says how it stands, and nothing is guessed.
    if (v.unsure) return [outage ? 'On hold' : SHORT[item.says] || item.says || 'Looking'];
    var text = window.MM.downloads.pill(v, outage).text;
    return [SHORT[text] || text];
  }

  function mark(card, name, wanted, make) {
    var node = card.querySelector('.' + name);
    if (wanted && !node) return make();
    if (!wanted && node) node.remove();
    return wanted ? node : null;
  }

  /* The grey picture under the coloured one, and the light along where they meet: there only
     while something is to come. */
  function pictures(card, fill) {
    var poster = card.querySelector('.watch-card__poster');
    var colour = poster.querySelector('.asked-colour');
    if (fill < 100) {
      mark(card, 'asked-grey', colour, function () {
        var grey = colour.cloneNode(false);
        grey.className = 'asked-grey';
        poster.insertBefore(grey, colour);
        return grey;
      });
      mark(card, 'asked-edge', true, function () {
        var edge = el('span', 'asked-edge');
        edge.setAttribute('aria-hidden', 'true');
        poster.insertBefore(edge, poster.querySelector('.watch-card__title'));
        return edge;
      });
      return;
    }
    function done() {
      if (card.classList.contains('is-filling')) return;
      toArray(card.querySelectorAll('.asked-grey, .asked-edge')).forEach(function (n) { n.remove(); });
    }
    if (card.isConnected && !core.reduceMotion() && card.querySelector('.asked-edge')) setTimeout(done, FILL_MS);
    else done();
  }

  function playButton(card, item, href) {
    var focused = card.querySelector('.asked-play') === document.activeElement;
    var play = mark(card, 'asked-play', href, function () {
      var a = el('a', 'asked-play');
      a.setAttribute('aria-label', 'Play ' + item.title);
      a.appendChild(icon('i-play'));
      if (card.isConnected) a.classList.add('is-new');
      card.querySelector('.watch-card__link').after(a);
      return a;
    });
    // Not written again where it is the same: address.js adds where to come back to.
    if (play && play.getAttribute('data-play') !== href) {
      play.setAttribute('data-play', href);
      play.setAttribute('href', href);
    }
    if (!play && focused) card.querySelector('.watch-card__link').focus({ preventScroll: true });
  }

  /* Write how *item* stands into its card, leaving the card, its picture and the focus where they are. */
  function paint(card, item) {
    var v = view(item);
    var fill = Math.max(0, Math.min(100, Math.floor(v.fill)));
    var days = daysHere(item);
    var said = says(item, v);
    var line = card.querySelector('.asked-state');
    card.style.setProperty('--fill', String(fill));
    card.classList.toggle('is-filling', fill < 100);
    card.classList.toggle('is-going', fill < 100 && !outage && (v.state === 'downloading' || v.state === 'almost_ready'));
    pictures(card, fill);
    card.setAttribute('data-asked-state', days === null ? v.state : 'new');
    mark(card, 'asked-new', days !== null, function () {
      var badge = el('span', 'watch-badge asked-new', 'New');
      badge.setAttribute('aria-hidden', 'true');
      return card.querySelector('.watch-card__poster').appendChild(badge);
    });
    card.classList.toggle('is-soft', !isThere(v) && !v.play && v.state !== 'downloading' && v.state !== 'almost_ready');
    var dot = !!said[1];
    var whole = said[2] || '';
    if (line.textContent !== said[0] + whole || !!line.querySelector('.asked-state__dot') !== dot) {
      line.textContent = '';
      if (dot) line.appendChild(el('span', 'asked-state__dot'));
      var text = line.appendChild(el('span', 'asked-state__text', said[0]));
      if (whole) {
        text.setAttribute('aria-hidden', 'true');
        line.appendChild(el('span', 'sr-only', whole));
      }
    }
    var href = !v.arriving && v.play && v.play.indexOf('/watch/play/') === 0 ? v.play : null;
    card.classList.toggle('is-playable', !!href);
    playButton(card, item, href);
  }

  function card(item) {
    var node = watch.browse.card(item);
    if (!node) return null;
    var picture = node.querySelector('.watch-card__poster img');
    if (picture) picture.classList.add('asked-colour');
    var sub = node.querySelector('.watch-card__sub');
    if (item.subtitle) core.caption(sub, item.subtitle);
    node.classList.add('watch-card--asked');
    node.setAttribute('data-asked', item.key);
    var link = node.querySelector('.watch-card__link');
    link.insertBefore(el('span', 'asked-state'), link.querySelector('.watch-card__poster').nextSibling);
    paint(node, item);
    return node;
  }

  /* ── The row ── */

  function scroller() { return section.querySelector('.watch-row__scroll'); }

  function cardsShown() {
    return toArray(scroller().children).filter(function (n) {
      return n.hasAttribute('data-asked') && !n.classList.contains('is-kept');
    });
  }

  function startRow() {
    if (watch.rows) watch.rows.init(section.querySelector('.watch-row__viewport'));
    watch.expand.row(section);
    watch.address.putRowsBack(section);
  }

  function count() {
    section.setAttribute('data-row-total', String(items.length));
    section.querySelector('.watch-row__viewport').toggleAttribute('data-row-more', items.length > ROW_MAX);
  }

  function makeSection() {
    section = el('section', 'watch-row asked-row');
    section.setAttribute('data-row-id', ID);
    section.appendChild(watch.expand.head(ID, TITLE));
    var viewport = el('div', 'watch-row__viewport');
    viewport.setAttribute('data-row-kind', ID);
    var strip = el('div', 'watch-row__scroll');
    strip.setAttribute('tabindex', '0');
    strip.setAttribute('role', 'region');
    strip.setAttribute('aria-label', TITLE);
    viewport.appendChild(strip);
    section.appendChild(viewport);
    var said = el('p', 'sr-only');
    said.setAttribute('role', 'status');
    section.appendChild(said);
    there = {};
    items.slice(0, ROW_MAX).forEach(function (item) {
      var node = card(item);
      if (node) strip.appendChild(node);
      there[item.key] = isThere(view(item));
    });
    count();
  }

  /* What has come since it was last drawn is lit, and said once. */
  function arrivals() {
    var by = byKey(items);
    var arrived = cardsShown().filter(function (node) {
      var key = node.getAttribute('data-asked');
      var now = isThere(view(by[key]));
      var came = now && there[key] === false;
      there[key] = now;
      return came;
    });
    if (!arrived.length) return;
    arrived.forEach(celebrate);
    section.querySelector('[role="status"]').textContent =
      arrived.map(function (node) { return by[node.getAttribute('data-asked')].title; }).join(', ') +
      (arrived.length === 1 ? ' is' : ' are') + ' ready to watch.';
  }

  function skeleton() {
    var next = anchor.nextElementSibling;
    return next && next.classList.contains('asked-skel') ? next : null;
  }

  /* Put the row on the page in place of its skeleton, or let it grow in. */
  function show() {
    var skel = skeleton();
    if (skel) core.swap(skel, section);
    else anchor.after(section);
    startRow();
    if (!skel) watch.keep.growIn(section, false, function () { watch.expand.row(section); });
  }

  function noRow() {
    var skel = skeleton();
    if (skel) watch.keep.foldAway(skel);
  }

  /* ── A newer answer ── */

  function frame(item) {
    return JSON.stringify(item, function (name, value) { return LIVE.indexOf(name) < 0 ? value : undefined; });
  }

  function byKey(list) {
    var found = {};
    list.forEach(function (item) { found[item.key] = item; });
    return found;
  }

  /* Put *made* in *node*'s place, with the focus. One whose title has just come goes on from the
     picture on the screen, so its colour runs up from where it stood. */
  function replace(node, made, item) {
    var focus = document.activeElement;
    var button = focus && focus.classList.contains('asked-play');
    var focused = node.contains(focus);
    var filling = node.classList.contains('is-filling') && !made.classList.contains('is-filling');
    var shown = filling && node.querySelector('.asked-colour');
    if (shown && !shown.hasAttribute('data-broken') && made.querySelector('.asked-colour')) {
      made.querySelector('.asked-colour').replaceWith(shown);
      ['.asked-grey', '.asked-edge'].forEach(function (part) {
        var old = node.querySelector(part);
        if (old) made.querySelector('.watch-card__poster').insertBefore(old, part === '.asked-grey' ? shown : made.querySelector('.watch-card__title'));
      });
      made.style.setProperty('--fill', node.style.getPropertyValue('--fill'));
      made.classList.add('is-filling');
    }
    node.replaceWith(made);
    if (filling) {
      void made.offsetWidth; // where the colour runs from
      paint(made, item);
    }
    if (focused) ((button && made.querySelector('.asked-play')) || made.querySelector('.watch-card__link')).focus({ preventScroll: true });
  }

  /* Bring the row to *fresh*: what is over settles out of it, what is new or
     has moved on takes its place. */
  function update(fresh) {
    var before = byKey(items);
    items = fresh;
    var wanted = fresh.slice(0, ROW_MAX);
    var here = {};
    var over = [];
    var play = core.flip(cardsShown());
    cardsShown().forEach(function (node) {
      var key = node.getAttribute('data-asked');
      if (wanted.some(function (item) { return item.key === key; })) here[key] = node;
      else over.push(node);
    });
    var order = wanted.map(function (item) {
      var node = here[item.key];
      if (node && frame(before[item.key]) === frame(item)) {
        paint(node, item);
        return node;
      }
      var made = card(item);
      if (!made) return null;
      if (node) {
        replace(node, made, item);
      } else {
        scroller().appendChild(made);
        core.fadeIn(made);
      }
      return made;
    }).filter(Boolean);
    // Not before the new ones stand: the last card of a row takes the row with it.
    over.forEach(function (node) {
      delete there[node.getAttribute('data-asked')];
      drop(node);
    });
    var now = cardsShown();
    if (order.some(function (node, i) { return now[i] !== node; })) {
      var focus = document.activeElement;
      var left = scroller().scrollLeft;
      order.forEach(function (node) { scroller().appendChild(node); });
      // What comes first is seen by whoever stands at the row's start.
      scroller().scrollTo({ left: left, behavior: 'instant' });
      // Moving a node takes the focus off what is in it.
      if (focus && document.activeElement !== focus && section.contains(focus)) focus.focus({ preventScroll: true });
      play();
    }
    arrivals();
    count();
    watch.expand.row(section);
  }

  /* Light goes once over a poster whose title has come. */
  function celebrate(node) {
    if (core.reduceMotion()) return;
    var sweep = el('span', 'asked-sweep');
    sweep.setAttribute('aria-hidden', 'true');
    node.classList.add('asked-arriving');
    node.querySelector('.watch-card__poster').appendChild(sweep);
    setTimeout(function () { // the grid's copies and a moved card do not play it again
      sweep.remove();
      node.classList.remove('asked-arriving');
    }, SWEEP_MS);
  }

  function drop(node) {
    var focused = node.contains(document.activeElement);
    var left = watch.keep.fromRow(node, section, node.getClientRects().length > 0, '.watch-card__link');
    if (focused && left.focus) core.focusSoftly(left.focus);
  }

  function take(data) {
    var fresh = (data.items || []).filter(function (item) { return item && item.key; });
    if (data.complete === false) {
      // Nothing is known of what is on its way: it stays as it was.
      var here = byKey(fresh);
      fresh = fresh.concat(known.filter(function (item) { return item.state !== 'ready' && !here[item.key]; }));
    }
    known = fresh;
    setup = data.setup || '';
    put(known.filter(notContinued));
  }

  function notContinued(item) { return !watch.marks.continues(item.held_ref); }

  function put(fresh) {
    if (section && section.isConnected && fresh.length) {
      update(fresh);
    } else if (fresh.length) {
      items = fresh;
      makeSection();
      show();
    } else if (section && section.isConnected) {
      items = [];
      cardsShown().forEach(drop);
      section = null;
    } else {
      noRow();
    }
  }

  /* The strip has a newer word: each card says it where it stands. A title that has come or
     gone since the last one is for the row's own answer to place. */
  function heard(strip) {
    if (strip.lost) return; // what it said last stays
    own = byKey(strip.own || []);
    outage = (strip.chip && strip.chip.outage) || strip.outage || null;
    var of = Object.keys(own).sort().map(function (key) { return key + ':' + (own[key].state === 'ready'); }).join();
    var changed = heardOf !== null && of !== heardOf;
    heardOf = of;
    if (section && section.isConnected) {
      var by = byKey(items);
      cardsShown().forEach(function (node) { paint(node, by[node.getAttribute('data-asked')]); });
      arrivals();
    }
    if (changed) soon(0);
  }

  function settled() {
    asking = null;
    var next = again;
    again = null;
    if (next) soon(0, next.own);
  }

  function ask() {
    if (asking) return asking;
    askedAt = Date.now();
    asking = window.MM.api.get(ASKED_URL).then(function (data) {
      // Not over a row on show an answer from before the person's own mark or undo, which asks anew.
      if (!section || !(dueOwn || (again && again.own))) take(data);
    }).then(settled, function (err) {
      if (!section) noRow();
      settled();
      throw err;
    });
    return asking;
  }

  function refresh() { ask().catch(function () { /* it stays as it is until something asks again */ }); }

  /* Ask again *ms* from now, or once the last asking is long enough ago, which the person's
     *own* mark does not wait for. One on its way may have been answered before what called
     for this. */
  function soon(ms, own) {
    if (anchor.closest('.is-behind') || (dueOwn && !own)) return;
    clearTimeout(due);
    dueOwn = !!own;
    due = setTimeout(function () {
      dueOwn = false;
      if (asking) again = { own: own || !!(again && again.own) };
      else refresh();
    }, own ? ms : Math.max(ms, askedAt + AGAIN_MS - Date.now(), 0));
  }

  /* ── Its grid ── */

  function gridOf() {
    function page() { return { cards: items.map(card).filter(Boolean), next: null }; }
    var empty = { title: 'Nothing to show here now', text: 'What you ask for shows up here until you start it.', link: 'Back to all rows', href: '/' };
    if (section) return Object.assign(page(), { total: items.length, empty: empty });
    return { cards: [], next: 'first', empty: empty, fetchPage: function () { return ask().then(page); } };
  }

  if (!anchor || !watch.expand) return;
  watch.expand.source(ID, gridOf);

  document.addEventListener('mm:watch-marked', function (e) {
    var shown = items.some(function (item) { return e.detail.refs.indexOf(item.held_ref) >= 0; });
    soon(shown ? SETTLE_MS : 0, true);
  });
  document.addEventListener('mm:watch-continue', function () {
    var left = items.filter(notContinued);
    if (left.length < items.length) put(left);
    soon(SETTLE_MS); // what left it may have been watched, so the server is asked first
  });
  document.addEventListener('mm:title-changed', function () { soon(0); });
  document.addEventListener('visibilitychange', function () { if (!document.hidden) soon(0); });
  window.addEventListener('pageshow', function (e) { if (e.persisted) soon(0); });

  window.MM.downloading.subscribe(heard);
  // Behind the pane or title the page was opened at, it waits for that one's files (watch/behind.js).
  if (anchor.closest('.is-behind')) document.addEventListener('mm:home-shown', refresh, { once: true });
  else refresh();
})();
