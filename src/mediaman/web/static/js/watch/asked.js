/* Watch page: the row of what the person asked to download and has not watched,
 * under the lead. A title still to come says what its row in the Downloads panel
 * says, over the same bar, and opens the panel there; one that can be played,
 * plays. The row's own answer says which titles are in it; the header's strip
 * (downloading.js) says how each stands, so this asks nothing on a timer. It
 * loads after the page, follows what is watched, asked for or arrives
 * while the page is open, and is not there when it has nothing to show. What
 * stands in Continue watching is not repeated in it.
 * Needs downloading.js, downloads/say.js, watch/core.js, watch/address.js, watch/keep.js, watch/marks.js,
 * watch/search.js, watch/grid.js, watch/expand.js, watch/browse.js and, for
 * a press, downloads/panel.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch.core;
  var el = core.el;
  var toArray = core.toArray;

  var ASKED_URL = '/api/watch/asked';
  var ID = 'asked';
  var TITLE = 'You asked for';
  var ROW_MAX = 20; // the rest are in the grid
  var AGAIN_MS = 5000; // at least, from one asking to the next
  var SWEEP_MS = 1400; // past the arrival's animations
  var SETTLE_MS = 900; // a card just marked shows its mark before it goes
  // What a card asked for may change without being drawn anew.
  var LIVE = ['state', 'download_state', 'download_pct', 'started', 'arrived_at', 'ready_note', 'release_date', 'play', 'says'];
  var anchor = core.byId('watch-asked');

  var section = null;
  var known = []; // what the server last said
  var items = []; // as they are shown
  var waits = {}; // the strip's rows, as the panel lists them, by key
  var chip = null; // and what is over all of them
  var heardOf = null; // which of the strip's titles there were
  var there = {}; // whether each card on the row was ready when last drawn
  var due = null; // the timer of an asking that something called for
  var dueOwn = false; // what called for it is the person's own doing
  var again = null; // the same, come due while one was on its way: { own }
  var askedAt = 0;
  var asking = null;

  /* ── What a card says ── */

  /* How the title stands. While it is waited for, the panel's row says it; else what the row's
     own answer says, and nothing is guessed. *done*: it can be watched. */
  function view(item) {
    var row = waits[item.key];
    if (row) {
      var D = window.MM.downloads;
      var told = D.tell(row, D.over(chip));
      var some = row.ready > 0 ? row.ready + ' ready · ' : '';
      return { done: false, line: some + told.short, said: told.said && some + told.said, told: told, percent: row.percent };
    }
    if (item.state === 'ready') return { done: true, line: 'Ready', play: item.play };
    // The day is the server's own word, in the panel's words for it.
    if (item.state === 'coming' && item.release_date) return { done: false, line: window.MM.downloads.tell({ state: 'later', out: item.release_date }).short };
    return { done: false, line: item.says || '' };
  }

  function mark(card, name, wanted, make) {
    var node = card.querySelector('.' + name);
    if (wanted && !node) return make();
    if (!wanted && node) node.remove();
    return wanted ? node : null;
  }

  /* The panel's bar, along the poster's foot. */
  function bar(card, item, v) {
    var node = mark(card, 'asked-bar', v.told && v.told.bar, function () {
      var progress = el('progress', 'watch-bar asked-bar');
      progress.setAttribute('max', '100');
      return card.querySelector('.watch-card__poster').appendChild(progress);
    });
    if (!node) return;
    var percent = Math.max(0, Math.min(100, v.percent));
    node.setAttribute('value', String(percent));
    node.setAttribute('aria-label', item.title + ', ' + Math.round(percent) + ' percent');
    node.classList.toggle('is-still', !!v.told.still);
    node.classList.toggle('is-placing', waits[item.key].state === 'placing');
  }

  /* Write how *item* stands into its card, leaving the card, its picture and the focus where they are. */
  function paint(card, item) {
    var v = view(item);
    var line = card.querySelector('.watch-card__sub');
    var said = v.said && v.said !== v.line ? v.said : '';
    if (line.textContent !== v.line + said) {
      line.textContent = '';
      var text = line.appendChild(el('span', '', v.line));
      if (said) {
        text.setAttribute('aria-hidden', 'true');
        line.appendChild(el('span', 'sr-only', said));
      }
    }
    bar(card, item, v);
    address(card.querySelector('.watch-card__link'), v);
    card.setAttribute('data-asked-state', v.done ? 'ready' : waits[item.key] ? waits[item.key].state : item.state);
  }

  function plays(v) { return v.done && !!v.play && v.play.indexOf('/watch/play/') === 0; }

  /* The card of one that can be played leads to the player: address.js then adds the way back.
     Not written again where it is the same, so that it keeps that. */
  function address(link, v) {
    if (!link.hasAttribute('data-page')) link.setAttribute('data-page', link.getAttribute('href') || '');
    var to = plays(v) ? v.play : link.getAttribute('data-page');
    if (link.getAttribute('data-to') === to) return;
    link.setAttribute('data-to', to);
    link.setAttribute('href', to);
  }

  /* One that can be played plays, one that is waited for opens Downloads at it. Any other press,
     and one for a new tab, goes where the link leads. */
  function pressed(e, item, link) {
    if (e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    var v = view(item);
    var chipButton = document.querySelector('.dl-chip');
    var panel = window.MM.downloads.panel;
    if (plays(v)) {
      e.preventDefault();
      window.location.assign(link.getAttribute('href'));
    } else if (waits[item.key] && chipButton && panel) {
      e.preventDefault();
      panel.open(chipButton, chipButton.hasAttribute('data-admin'), link, item.key);
    }
  }

  function card(item) {
    var node = watch.browse.card(item);
    if (!node) return null;
    node.classList.add('watch-card--asked');
    node.setAttribute('data-asked', item.key);
    var link = node.querySelector('.watch-card__link');
    // A pick's caption has its chip beside the line, which here says how the title stands.
    var caption = link.querySelector('.watch-card__cap');
    if (caption) caption.replaceWith(caption.querySelector('.watch-card__sub'));
    link.addEventListener('click', function (e) {
      // As it stands now: the card outlives the answer it was drawn from.
      pressed(e, byKey(items)[item.key] || item, link);
    });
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
      there[item.key] = view(item).done;
    });
    count();
  }

  /* What has come since it was last drawn is lit, and said once. */
  function arrivals() {
    var by = byKey(items);
    var arrived = cardsShown().filter(function (node) {
      var key = node.getAttribute('data-asked');
      var now = view(by[key]).done;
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

  /* Every card of a title says the same, on the row and in its grid, however long that is open. */
  function repaint() {
    var by = byKey(items);
    toArray(document.querySelectorAll('.watch-card--asked')).forEach(function (node) {
      var item = by[node.getAttribute('data-asked')];
      if (item) paint(node, item);
    });
  }

  /* Put *made* in *node*'s place, with the focus and the picture on the screen. */
  function replace(node, made) {
    var focused = node.contains(document.activeElement);
    var shown = node.querySelector('.watch-card__poster img');
    var picture = made.querySelector('.watch-card__poster img');
    if (shown && picture && !shown.hasAttribute('data-broken') && shown.getAttribute('src') === picture.getAttribute('src')) picture.replaceWith(shown);
    node.replaceWith(made);
    if (focused) made.querySelector('.watch-card__link').focus({ preventScroll: true });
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
        replace(node, made);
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
    repaint();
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
    waits = byKey(strip.rows || []);
    chip = strip.chip;
    var of = Object.keys(waits).sort().join();
    var changed = heardOf !== null && of !== heardOf;
    heardOf = of;
    repaint();
    if (section && section.isConnected) arrivals();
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
  // What was just asked for is the person's own doing: it stands first at once.
  document.addEventListener('mm:title-changed', function (e) {
    soon(0, !!e.detail && e.detail.download_state === 'queued');
  });
  document.addEventListener('visibilitychange', function () { if (!document.hidden) soon(0); });
  window.addEventListener('pageshow', function (e) { if (e.persisted) soon(0); });

  window.MM.downloading.subscribe(heard);
  // Behind the pane or title the page was opened at, it waits for that one's files (watch/behind.js).
  if (anchor.closest('.is-behind')) document.addEventListener('mm:home-shown', refresh, { once: true });
  else refresh();
})();
