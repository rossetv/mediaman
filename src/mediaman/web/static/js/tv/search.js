/**
 * Find: one list on the right, the words and the letters (keyboard.js) on the left.
 *
 * With no words the list is what the person asked for (app/asked): ready to watch, on the way, not
 * out yet, not found. With words it is what they find: the library's titles at each key, those from
 * beyond it once typing rests, and ideas from the AI where they are asked for. What was found and
 * still fits stays while more is looked for, what comes later goes after it, and the row the focus
 * is on never moves under it. The right edge says how far a title is, or what a press does.
 *
 * The field is a real <input> so the remote's own microphone can dictate into it; it takes the
 * browser's focus only when OK is pressed on it, so arrowing past never opens a TV's own keyboard.
 * "Type on a phone" asks the TV's phones for the words, which come back on tv.js's poll as
 * search_text; words typed here meanwhile go to the phones' box.
 *
 * While the app is up and nothing plays, app/arrived says every CHECK_MS what is ready: its count
 * stands on the Find tab (TV.asked.count(n), Home's answer gives it too), and what has come since
 * is said once, in a line at the foot that takes no focus.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var REST_MS = 600;       // typing at rest this long looks beyond the library too
  var FAR_MIN = 3;         // and only for a query of so many characters
  var ASK_EVERY_MS = 1500; // an AI answer in the making is asked after again
  var ASK_TRIES = 40;
  var MOST = 20;           // titles of a group, so that a weak TV keeps few alive
  var WAITING = 4;         // rows that stand for what is still looked for
  var SLOW_MS = 300;       // an answer longer in coming than this is said to be looked for
  var TELL_MS = 300;       // typing here at rest this long, while phones are asked, shows them the words
  var PHONE_MS = 20000;    // "Look at your phone" stays so long, unless a phone answers
  var MOVING_MS = 10000;   // what was asked for is read again this often while something of it downloads
  var STILL_MS = 30000;    // ... and this often while nothing does
  var CHECK_MS = 30000;    // what is ready is asked after this often
  var FIRST_MS = 2000;     // and first this long after someone is watching, Home's own asks before it
  var AFTER_MS = 1000;     // and after a film, once it has saved where it got to
  var NEWS_MS = 6000;
  var NEWS = 'is-news', HINT = 'is-hint';  // the lines at the foot that no film is spoken over with
  var SAID = 'mm-tv-said-';  // in storage, with the viewer's id: the arrivals' names they were told of
  var SAID_MOST = 4000;
  var TOLD = 'mm-tv-told-';  // what an older page kept there: each arrival's one name, its `arrival`
  // Stage pixels, as tv-search.css draws them.
  var HEAD = 66, ROW = 162, NOTE = 78, NOTE_UNDER = 32, QUIET = 90, GAP = 18, VIEW = 972;
  var NEAR = 1500;         // rows further than this from what shows are not drawn
  var LONG_NAME = 40;      // letters past which a name is drawn smaller
  var KIND = { movie: 'Film', show: 'Show' };
  var LIBRARY = /^(movie|show)-/;  // a library title's ref
  // Asking the AI again does not help with these.
  var FINAL = { unavailable: 1, paused: 1, limit: 1, limit_everyone: 1, too_short: 1 };

  var can = null;          // what this TV may do (GET me): {ai: bool}, once known
  var now = null;          // the Find screen as it is drawn
  var viewer = null;       // who watches, by id, as tv.js's poll says, or people.js as they are chosen
  var turn = 0;            // which of them it is: an answer asked for in another's turn is dropped
  var switching = false, chosenAt = 0;  // someone is being chosen; the last poll sent before they were
  var asked = null;        // app/asked's last answer for them, each card's `group` in it
  var missed = 0;          // how many times in a row it has not come since
  var missedAt = 0;        // the status of the last time: 0 where nothing answered

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function move(node, how) { node.style.webkitTransform = node.style.transform = how; }
  function within(node, box) { return Boolean(node) && box.contains(node); }
  function known(n) { return typeof n === 'number' && isFinite(n); }
  function idle() { return !document.hidden && window.MMTV.mode() === 'idle'; }

  /* ── how a title stands ── */

  /* What a title is known by while its ref turns from TMDB's into the library's as it arrives. */
  function idOf(card) {
    if (card.key) return card.key;
    if (/^tmdb-/.test(card.ref)) return card.ref.slice(5);
    return card.download && card.download.key || inLibrary(card);
  }
  function inLibrary(card) { return 'library ' + card.ref; }
  /* The title as what was asked for has it, which is read again while it moves; else as it was found. */
  function latest(card) { return asked && (asked.by[idOf(card)] || asked.by[inLibrary(card)]) || card; }

  /* What brings it, as say.js takes it, with no word of what plays already; null where nothing does,
     or where it only replaces what is here. */
  function coming(card, from) {
    var d = card.download, day = card.release_date;
    if (!d) {
      if (card.asked_state === 'arriving') d = { state: 'ready', arriving: true };
      else if (card.group === 'later' || card.asked_state === 'coming') d = { state: 'coming', day: day };
      else return null;
    } else if ((d.copy && LIBRARY.test(card.ref)) || (d.state === 'ready' && !d.arriving)) return null;
    var it = {};
    for (var name in d) if (d.hasOwnProperty(name)) it[name] = d[name];
    it.play = null;
    it.episodes = [];
    it.setup = from.setup || '';
    return it;
  }

  /* The right edge of a title: {play, text, quiet, icon, warn, pct}. */
  function edge(card, group, from) {
    var out = { play: false, text: '', quiet: false, icon: '', warn: false, pct: null };
    if (card.group === 'ready') { out.play = true; out.text = 'Play'; return out; }
    var it = coming(card, from);
    if (it) {
      // `play` is off `it`: what can be watched is read of the row as it came.
      var now = TV.rows.doing(card.download || it, from.outage, it.setup);
      out.text = now.text;
      out.pct = now.pct;
      out.warn = Boolean(it.stuck || it.state === 'needs_attention') && it.stuck !== 'room';
      out.quiet = it.state !== 'downloading' && it.state !== 'almost_ready' && !it.arriving;
      if (card.download && card.download.play && it.kind === 'show') out.warn = out.quiet = false;
      return out;
    }
    if (card.group === 'gone') { out.text = 'Couldn’t find it'; out.quiet = true; return out; }
    if (card.group === 'way' || (card.state && !LIBRARY.test(card.ref))) {
      out.text = from.outage && from.outage !== 'filing' ? 'On hold' : 'On its way';
      out.quiet = true;
      return out;
    }
    if (LIBRARY.test(card.ref)) {
      // Under "Here" the heading has said it.
      if (group === 'library') return out;
      out.text = 'Here';
      out.icon = 'i-check';
      out.quiet = true;
      return out;
    }
    // Held already, and why it cannot play: there is nothing to get.
    if (card.unplayed) { out.text = card.unplayed; out.quiet = true; return out; }
    if (from.outage === 'unavailable') return out;
    out.text = card.evicted ? 'Get it back' : card.release_date ? 'Get it when it’s out' : 'Get';
    out.icon = 'i-download';
    return out;
  }

  /* How much of the poster's colour has come. */
  function come(card, from) {
    var it = coming(card, from);
    if (it) return it.state === 'almost_ready' || it.arriving ? 100 : known(it.percent) ? it.percent : 0;
    return card.group === 'way' || card.group === 'gone' || (card.state && !LIBRARY.test(card.ref)) ? 0 : 100;
  }

  /* "Season 4 is", "Specials are": of what is new of a show. */
  function seasonIs(number) { return number ? 'Season ' + number + ' is' : 'Specials are'; }

  /* What stands under its name. */
  function facts(card, right, from) {
    var it = coming(card, from), out = [KIND[card.kind] || 'Film'];
    if (card.year) out.push(String(card.year));
    if (card.group === 'ready') {
      if (known(card.new_season)) out.push(seasonIs(card.new_season) + ' new');
      if (card.ready_note) out.push(card.ready_note);
      return out;
    }
    if (it && card.kind === 'show') {
      if (known(it.season)) out.push(it.season ? 'Season ' + it.season : 'Specials');
      else if (it.seasons && it.seasons.length > 1) out.push(it.seasons.length + ' seasons');
    }
    if (right.pct !== null && right.text.slice(-1) !== '%') out.push(Math.floor(right.pct) + '%');
    if (!it && !card.group && card.release_date) {
      var says = card.kind === 'show' ? 'Out ' : card.at_home ? 'At home from ' : 'In cinemas from ';
      out.push(says + TV.rows.day(card.release_date));
    }
    return out;
  }

  /* ── what the list holds, top to bottom ── */

  /* Under a list or a search that did not come. */
  function trouble(status) { return (status ? 'Something went wrong.' : TV.api.SILENT) + ' Try again in a moment.'; }

  /* What stops things coming, for the list of what was asked for. */
  function noteOf() {
    if (missed > 1) return (missedAt ? 'Something went wrong.' : TV.api.SILENT) + ' As it was a moment ago.';
    if (asked.setup) return 'An admin has to finish setting up downloads.';
    var notes = window.MM.downloads.notes(asked.outage, asked.stops, false);
    if (notes.length) return notes[0].title + '. ' + notes[0].line;
    if (asked.complete === false) return 'What is on its way can’t be seen right now.';
    // Where nothing moves for want of room; where something does, the rows that wait say so.
    var full = false;
    for (var i = 0; i < asked.way.length; i++) {
      var d = asked.way[i].download;
      if (d && /^(downloading|almost_ready)$/.test(d.state)) return '';
      full = full || Boolean(d && d.state === 'waiting_for_space' && !d.making);
    }
    return full ? 'There is no room on the disk. These carry on by themselves once there is.' : '';
  }

  function entries(s) {
    var out = [], used = {}, q = s.q;
    function head(text, ai) { out.push({ key: 'head ' + text, kind: 'head', text: text, ai: ai, h: HEAD }); }
    function quiet(key, text) { out.push({ key: 'quiet ' + key, kind: 'quiet', text: text, h: QUIET }); }
    function say(text, more, go) { out.push({ key: 'say', kind: 'say', text: text, more: more, go: go, busy: s.trying, h: ROW }); }
    function bones(from, to, ai) { for (var i = from; i < to; i++) out.push({ key: 'bone ' + (ai ? 'ai ' : '') + i, kind: 'bone', ai: ai, h: ROW }); }
    function titles(list, group, from, most) {
      for (var i = 0; i < list.length && i < most; i++) {
        if (!list[i] || !list[i].ref) continue;
        var id = idOf(list[i]);
        // One title stands once: ideas may name what was found.
        if (used[id]) continue;
        used[id] = true;
        out.push({ key: 'title ' + id, kind: 'title', card: latest(list[i]), group: group, from: from, h: ROW });
      }
    }
    function groups(list, group, text) {
      if (!list.length) return;
      head(text);
      titles(list, group, asked, Infinity);
    }

    if (!q) {
      if (!asked) {
        if (missed) say('Can’t show what you asked for', trouble(missedAt), function () { readAsked(s); });
        else bones(0, 3);
        return out;
      }
      var note = noteOf();
      if (note) out.push({ key: 'note', kind: 'note', text: note, h: NOTE });
      groups(asked.ready, 'ready', 'Ready to watch');
      groups(asked.way, 'way', 'On the way');
      groups(asked.later, 'later', 'Not out yet');
      groups(asked.gone, 'gone', 'Not found');
      if (!asked.ready.length && !asked.way.length && !asked.later.length && !asked.gone.length) {
        out.push({ key: 'empty', kind: 'empty', text: 'What would you like to watch?', more: 'Type the start of a name. What isn’t here yet can be fetched, and waits for you here.', h: 400 });
      }
      return out;
    }

    // Beyond the library may still answer: only then is it known that nothing can.
    var lost = s.near === 'failed' && s.far !== 'wait';
    if (s.library.length) { head('Here'); titles(s.library, 'library', s.from, MOST); }
    else if (s.near === 'wait' && s.slow) quiet('near', 'Looking in the library…');
    if (lost) {
      say(s.status === 429 ? 'Too many searches' : 'Can’t search right now', s.status === 429 ? 'Wait a moment, then try again.' : trouble(s.status), function () { again(s); });
    } else if (s.far === 'short') {
      quiet('short', q.length === 1 ? 'Two more letters look beyond the library.' : 'One more letter looks beyond the library.');
    } else if (s.far === 'failed') {
      head('Beyond the library');
      say('Only the library was searched', 'What lies beyond it can’t be reached right now.', function () { again(s); });
    } else if (s.more.length || s.far === 'wait') {
      // While the library has not answered, nothing is known not to be here.
      if (s.near !== 'wait' || !s.slow) head(s.from.outage === 'unavailable' ? 'Not here' : 'Not here yet');
      titles(s.more, 'more', s.from, MOST);
      if (s.far === 'wait') bones(s.more.length, WAITING);
    } else if (!s.library.length && !s.ideas) {
      out.push({ key: 'empty', kind: 'empty', text: 'Nothing called “' + q + '”', more: can && can.ai ? 'Check the letters, or ask for something like it.' : 'Check the letters.', h: 300 });
    }
    if (!s.ideas) return out;
    head('Ideas', true);
    if (s.ideas.state === 'wait') { quiet('ideas', 'Thinking of something like it…'); bones(0, 3, true); }
    else if (s.ideas.state === 'failed') quiet('ideas', s.ideas.said);
    else titles(s.ideas.list, 'ideas', s.from, MOST);
    return out;
  }

  /* ── drawing it ── */

  function icon(into, name) {
    var made = name && TV.rows.glyph(name);
    if (made) into.appendChild(made);
  }

  function made(s, e) {
    var node;
    if (e.kind === 'title' || e.kind === 'say') {
      node = element('button', 'tv-f-row' + (e.kind === 'say' ? ' is-say' : ''));
      node.setAttribute('type', 'button');
      node.setAttribute('data-f', '');
      node.onclick = TV.safe(function () { press(s, node.mmEntry); });
      if (e.kind === 'title') node.mmPic = node.appendChild(element('span', 'tv-f-pic'));
      var words = node.appendChild(element('span', 'tv-f-words'));
      node.mmName = words.appendChild(element('b'));
      node.mmFacts = words.appendChild(element('small'));
    } else if (e.kind === 'empty') {
      node = element('div', 'tv-f-empty');
      node.appendChild(element('h1'));
      node.appendChild(element('p'));
    } else {
      node = element(e.kind === 'head' ? 'h2' : e.kind === 'bone' ? 'div' : 'p', e.kind === 'head' ? '' : 'tv-f-' + e.kind + (e.ai ? ' is-ai' : ''));
      if (e.kind === 'quiet' || e.kind === 'note') node.setAttribute('role', 'status');
    }
    node.classList.add('is-new');
    return node;
  }

  /* What *node* shows of *e*, only what has changed drawn anew, so that a bar runs on and nothing blinks. */
  function dress(node, e) {
    node.mmEntry = e;
    if (e.kind === 'title') { title(node, e); return; }
    var looks = [e.text, e.more, e.busy].join('|');
    if (node.mmLooks === looks) return;
    node.mmLooks = looks;
    if (e.kind === 'say') {
      node.mmName.textContent = e.text;
      node.mmFacts.textContent = e.more;
      ending(node, { play: false, text: e.busy ? 'Trying…' : 'Try again', quiet: false, icon: 'i-rotate-right', warn: false, pct: null });
    } else if (e.kind === 'empty') {
      node.children[0].textContent = e.text;
      node.children[1].textContent = e.more;
    } else if (e.kind !== 'bone') {
      node.textContent = '';
      icon(node, e.ai ? 'i-sparkles' : e.kind === 'note' ? 'i-circle-info' : '');
      node.appendChild(document.createTextNode(e.text));
    }
  }

  function title(node, e) {
    var card = e.card, name = String(card.title || ''), right = edge(card, e.group, e.from), said = facts(card, right, e.from);
    node.mmCard = card;
    if (node.mmName.textContent !== name) {
      node.mmName.textContent = name;
      node.mmName.className = name.length > LONG_NAME ? 'is-long' : '';
      TV.rows.standIn(node.mmPic, name, card.kind === 'show');
    }
    if (node.mmSaid !== said.join('|')) {
      node.mmSaid = said.join('|');
      node.mmFacts.textContent = '';
      for (var i = 0; i < said.length; i++) node.mmFacts.appendChild(element('span', '', said[i]));
    }
    node.setAttribute('aria-label', [name].concat(said, right.text || []).join(', '));
    ending(node, right);
    if (node.mmSrc !== card.poster) { node.mmSrc = card.poster; picture(node, false); }
    TV.rows.veil(node.mmPic, come(card, e.from));
  }

  function ending(node, right) {
    var kind = [right.play, right.quiet, right.icon, right.warn, right.pct !== null, !right.text].join('|');
    var end = node.mmEnd;
    if (node.mmEndKind !== kind) {
      node.mmEndKind = kind;
      if (end) node.removeChild(end);
      end = node.mmEnd = null;
      if (!right.text) return;
      end = node.mmEnd = node.appendChild(element('span', right.play ? 'tv-f-play' : 'tv-f-end' + (right.quiet ? ' is-quiet' : '')));
      icon(end, right.play ? 'i-play' : right.icon);
      if (right.warn) end.appendChild(element('i', 'tv-f-warn', '!'));
      end.mmText = end.appendChild(element('span'));
      if (right.pct !== null) end.mmBar = end.appendChild(element('i', 'tv-f-bar')).appendChild(element('i'));
    }
    if (!end) return;
    if (end.mmText.textContent !== right.text) end.mmText.textContent = right.text;
    if (end.mmBar) move(end.mmBar, 'scaleX(' + right.pct / 100 + ')');
  }

  /* The poster of a title near what shows; the rest hold none. */
  function picture(node, near) {
    var img = node.mmImg, pic = node.mmPic;
    if (img && (!near || img.mmSrc !== node.mmSrc)) {
      if (img.parentNode) img.parentNode.removeChild(img);
      img = node.mmImg = null;
    }
    if (!near || img) return;
    pic.classList[node.mmSrc ? 'remove' : 'add']('is-none');
    if (!node.mmSrc) return;
    img = node.mmImg = element('img');
    img.mmSrc = node.mmSrc;
    img.setAttribute('alt', '');
    img.onerror = function () {
      if (img.parentNode) img.parentNode.removeChild(img);
      pic.classList.add('is-none');
    };
    img.src = String(node.mmSrc);
    pic.insertBefore(img, pic.firstChild);
  }

  function plays(e) { return e.kind === 'title' && e.card.group === 'ready' && Boolean(e.card.rating_key); }

  /* The list as it is now. The row under the focus keeps its place on the screen, whatever came or
     went about it; one that went gives the focus to the row now in its place, and so does the row
     that Back would come to, under another screen. What the focus is given so, or what its row has
     come to do, takes no OK for a moment: the press was for what stood there before. */
  function paint(s) {
    var under = TV.screen.top() !== 'search';
    var at = under ? s.on : TV.focus.current(), inList = within(at, s.list), was = inList ? at.mmEntry : null, place = inList ? rowsOf(s).indexOf(at) : -1;
    var all = entries(s), nodes = {}, y = 0, i, node;
    for (i = 0; i < all.length; i++) {
      node = s.nodes[all[i].key] || made(s, all[i]);
      nodes[all[i].key] = node;
      all[i].node = node;
      dress(node, all[i]);
    }
    for (var key in s.nodes) if (s.nodes.hasOwnProperty(key) && !nodes[key]) s.list.removeChild(s.nodes[key]);
    var next = s.list.firstChild;
    for (i = 0; i < all.length; i++) {
      if (all[i].node === next) next = next.nextSibling;
      else s.list.insertBefore(all[i].node, next);
    }
    for (i = 0; i < all.length; i++) {
      // A note is as tall as its lines, which its words and the TV's letters decide.
      if (all[i].kind === 'note' && all[i].node.offsetHeight) all[i].h = all[i].node.offsetHeight + NOTE_UNDER;
      if (all[i].kind === 'head' && i) y += GAP;
      all[i].y = y;
      all[i].node.style.top = y + 'px';
      y += all[i].h;
    }
    s.nodes = nodes;
    s.all = all;
    s.total = y;
    if (inList && !within(at, s.list)) {
      var left = rowsOf(s), next = left[Math.min(place, left.length - 1)] || s.key;
      if (under) {
        s.on = next;
        TV.screen.instead(at, next);
        lift(s, s.up);
      } else {
        TV.focus.to(next);
        TV.screen.hold();
      }
      return;
    }
    if (inList) still(s, function () { lift(s, s.up + at.mmEntry.y - was.y, true); });
    else lift(s, wanted(s));
    if (inList && !under && plays(was) !== plays(at.mmEntry)) TV.screen.hold();
  }

  function rowsOf(s) { return Array.prototype.slice.call(s.list.querySelectorAll('[data-f]')); }

  /* What `fn` moves happens at once: nobody moved it. */
  function still(s, fn) {
    s.list.style.webkitTransition = s.list.style.transition = 'none';
    fn();
    // Read, so that the browser takes the move in before its transition is back.
    void s.list.offsetWidth;
    s.list.style.webkitTransition = s.list.style.transition = '';
  }

  /* The furthest the list goes up: it stops at the top of a row or a heading, never through one. */
  function furthest(s) {
    var most = s.total - VIEW;
    for (var i = 0; most > 0 && i < s.all.length; i++) if (s.all[i].y >= most) return s.all[i].y;
    return 0;
  }
  /* Where the focus wants the list: the focused row with two before it, and their heading; from the
     letters, its top, or the ideas just asked for. */
  function wanted(s) {
    var at = TV.focus.current(), i;
    if (within(at, s.list)) {
      i = s.all.indexOf(at.mmEntry);
      if (i < 2) return 0;
      return s.all[Math.max(0, i - (s.all[i - 1].kind === 'head' ? 3 : 2))].y;
    }
    if (s.held) return s.up;
    for (i = 0; s.ideas && i < s.all.length; i++) if (s.all[i].key === 'head Ideas') return s.all[i].y;
    return 0;
  }
  /* The list *up* so far, though no further than it goes, unless `kept` holds a row in its place. */
  function lift(s, up, kept) {
    up = Math.max(0, kept ? up : Math.min(furthest(s), up));
    s.up = up;
    move(s.list, up ? 'translateY(' + -up + 'px)' : '');
    for (var i = 0; i < s.all.length; i++) {
      var e = s.all[i], node = e.node, far = e.y < up - NEAR || e.y > up + NEAR;
      node.classList[e.y < up ? 'add' : 'remove']('is-past');
      if (far) node.classList.remove('is-new');
      node.classList[far ? 'add' : 'remove']('is-far');
      if (node.mmPic) picture(node, !far);
    }
  }

  /* ── presses and moves ── */

  function press(s, e) {
    if (e.kind === 'say') {
      if (s.trying) return;
      s.trying = true;
      paint(s);
      e.go();
      return;
    }
    var card = e.card;
    if (plays(e)) TV.play(card);
    else TV.screen.push('title', { ref: card.ref, title: card.title, kind: card.kind });
  }

  /* The row a move to the list lands on: where it was left, or its first; the first of the ideas just come. */
  function landing(s) {
    var rows = rowsOf(s), i;
    if (s.fresh) {
      s.fresh = false;
      for (i = 0; i < rows.length; i++) if (rows[i].mmEntry.group === 'ideas') return rows[i];
    }
    for (i = 0; i < rows.length; i++) if (rows[i].mmEntry.key === s.last) return rows[i];
    return rows[0] || false;
  }
  /* From the left: sideways past either end of a line comes to the list, one press from both; down
     past the last stays. */
  function fromLeft(dir, item) {
    var s = now;
    if (dir === 'left' || dir === 'right') return landing(s);
    var last = s.ask.getAttribute('hidden') === null ? s.ask : s.phone;
    return dir === 'down' && item === last ? false : null;
  }
  /* From the list: left to the near end of the line it was left from; right, at the screen's edge,
     goes nowhere. */
  function fromList(dir) {
    if (dir !== 'left') return false;
    var line = (now.key || now.field).parentNode.querySelectorAll('[data-f]');
    return line[line.length - 1];
  }

  /* ── asking ── */

  /* `text` without the halves of emoji left alone (by a cut, or a phone's words), which would make
     encodeURIComponent throw. */
  function unsplit(text) {
    var out = '';
    for (var i = 0; i < text.length; i++) {
      var c = text.charCodeAt(i);
      if (c >= 0xD800 && c <= 0xDBFF) {
        var d = text.charCodeAt(i + 1);
        if (d >= 0xDC00 && d <= 0xDFFF) { out += text.charAt(i) + text.charAt(i + 1); i += 1; }
      } else if (c < 0xDC00 || c > 0xDFFF) {
        out += text.charAt(i);
      }
    }
    return out;
  }

  function query(s) { return unsplit(s.field.value).replace(/^\s+|\s+$/g, ''); }

  function plain(text) {
    text = String(text || '').toLowerCase();
    // Without the accents, where the browser knows how.
    if (text.normalize) text = text.normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    return ' ' + text.replace(/[’'`]/g, '').replace(/[\s!-/:-@[-`{-~–—…]+/g, ' ').replace(/^ | $/g, '');
  }
  /* The titles that have a word beginning as the query goes. */
  function fits(list, q) {
    var words = plain(q);
    return list.filter(function (card) { return plain(card.title).indexOf(words) >= 0; });
  }
  /* *got* with those that already stood in their old order first: nothing that stands moves. */
  function after(old, got) {
    var by = {}, kept = [], i;
    for (i = 0; i < got.length; i++) by[idOf(got[i])] = got[i];
    for (i = 0; i < old.length; i++) if (by[idOf(old[i])]) { kept.push(by[idOf(old[i])]); by[idOf(old[i])] = null; }
    for (i = 0; i < got.length; i++) if (by[idOf(got[i])]) kept.push(got[i]);
    return kept;
  }

  function changed(s) {
    var q = query(s);
    s.args.q = s.field.value;
    write(s);
    tellSoon(s);
    if (q === s.q) return;
    clearTimeout(s.rest);
    clearTimeout(s.slowly);
    s.q = q;
    s.seq += 1;
    s.askNo += 1;
    s.ideas = null;
    s.fresh = s.slow = s.trying = s.held = false;
    s.last = null;
    s.near = q ? 'wait' : 'done';
    s.far = q.length < FAR_MIN ? 'short' : 'wait';
    // The library answers in a moment, and what it found for the letters before stands till then.
    if (!q) s.library = [];
    s.more = s.far === 'wait' ? fits(s.more, q) : [];
    showAsk(s);
    paint(s);
    if (!q) return;
    var seq = s.seq;
    find(s, true);
    s.slowly = setTimeout(TV.safe(function () {
      if (seq !== s.seq || now !== s || s.near !== 'wait') return;
      s.slow = true;
      s.library = fits(s.library, q);
      paint(s);
    }), SLOW_MS);
    if (s.far === 'wait') s.rest = setTimeout(TV.safe(function () { find(s, false); }), REST_MS);
  }

  /* `near`: the library alone, as each key is typed. `quiet`: what is shown is this search's own,
     and stays where the answer does not come. */
  function find(s, near, quiet) {
    var seq = s.seq;
    TV.api.get('app/search?q=' + encodeURIComponent(s.q) + (near ? '&only=library' : ''), function (status, got) {
      // The whole answer, come first, is not undone by the library's alone.
      if (seq !== s.seq || now !== s || (near && s.whole === seq) || (quiet && status !== 200)) return;
      var alone = near && s.far !== 'wait';
      if (!near || alone) s.trying = false;
      if (status !== 200) {
        s.status = status;
        if (near) { s.near = 'failed'; s.library = []; }
        else s.far = 'failed';
        // The library's own search was dropped for this one.
        if (s.alone === seq && s.near === 'wait') s.near = 'failed';
      } else {
        s.near = 'done';
        s.from = { outage: got.outage || null, setup: got.setup || '' };
        s.library = within(TV.focus.current(), s.list) ? after(s.library, got.library || []) : got.library || [];
        if (!near) {
          s.whole = seq;
          s.more = after(s.more, got.elsewhere || []);
          s.far = got.elsewhere_failed === true ? 'failed' : 'done';
        }
      }
      paint(s);
      if (s.far !== 'wait') TV.screen.ready(s.el);
    }, function () {
      if (seq !== s.seq || now !== s) return false;
      // The whole search asks the library too.
      if (near && (s.far === 'wait' || s.whole === seq)) s.alone = seq;
      return !near || s.alone !== seq;
    });
  }

  function again(s) { find(s, s.far === 'short'); }

  /* ── what was asked for ── */

  function readAsked(s) {
    var mine = turn;
    clearTimeout(s.tick);
    // As someone is chosen the server still answers for whoever watched before; `watch` reads it.
    if (switching) return;
    TV.api.get('app/asked', function (status, got) {
      if (now !== s || mine !== turn) return;
      if (status === 200 && Array.isArray(got.way)) takeAsked(got);
      else { missed += 1; missedAt = status; }
      if (!s.q) s.trying = false;
      askedSoon(s);
      paint(s);
      if (!s.q) TV.screen.ready(s.el);
    }, function () { return now === s && mine === turn; });
  }
  /* Of an answer that lacks shows that are ready, those it lacks stay as they stood. */
  function keptReady(was, got) {
    var there = {}, had = {};
    var groups = ['ready', 'way', 'later', 'gone'];
    for (var g = 0; g < groups.length; g++) {
      var list = got[groups[g]] || [];
      for (var i = 0; i < list.length; i++) if (list[i] && list[i].ref) there[idOf(list[i])] = g ? null : list[i];
    }
    var kept = was.map(function (card) {
      var id = idOf(card);
      had[id] = true;
      return id in there ? there[id] : card.kind === 'show' ? card : null;
    }).filter(Boolean);
    return (got.ready || []).filter(function (card) { return card && card.ref && !had[idOf(card)]; }).concat(kept);
  }
  function takeAsked(got) {
    var groups = ['ready', 'way', 'later', 'gone'], by = {}, old = got.complete === false && asked;
    if (asked && got.ready_complete === false) got.ready = keptReady(asked.ready, got);
    for (var g = 0; g < groups.length; g++) {
      var list = (got[groups[g]] || []).filter(function (card) { return card && card.ref; });
      // With downloads out of reach it cannot name them: those it named last stand.
      if (old && g && !list.length) list = old[groups[g]].filter(function (card) { return !by[idOf(card)]; });
      got[groups[g]] = list;
      for (var i = 0; i < list.length; i++) {
        list[i].group = groups[g];
        by[idOf(list[i])] = by[inLibrary(list[i])] = list[i];
      }
    }
    got.by = by;
    asked = got;
    missed = 0;
    count(got.ready.length, got.ready_complete);
  }
  function askedSoon(s) {
    clearTimeout(s.tick);
    var moving = asked && asked.way.some(function (card) { return card.download && /^(downloading|almost_ready)$/.test(card.download.state); });
    s.tick = setTimeout(TV.safe(function () {
      if (now !== s) return;
      // Under a title's page or a film it waits, and asks nothing.
      if (TV.screen.top() === 'search' && idle()) readAsked(s); else askedSoon(s);
    }), moving ? MOVING_MS : STILL_MS);
  }

  /* Back on Find from a title's page, or from a film: what was asked for, or found, may stand otherwise now. */
  function returned(s) {
    readAsked(s);
    if (s.q && s.near !== 'wait' && s.far !== 'wait' && s.near !== 'failed') find(s, s.far === 'short', true);
  }

  /* ── ideas from the AI, where this TV may ask ── */

  function showAsk(s) {
    var on = Boolean(can && can.ai), state = s.ideas ? s.ideas.state : '';
    if (!on) {
      if (TV.focus.current() === s.ask) TV.focus.to(s.phone);
      s.ask.setAttribute('hidden', '');
      return;
    }
    s.ask.removeAttribute('hidden');
    s.ask.classList[state === 'wait' ? 'add' : 'remove']('is-busy');
    s.ask.classList[s.q.length < FAR_MIN ? 'add' : 'remove']('is-dim');
    s.askSaid.textContent = state === 'wait' ? 'Thinking…' : state === 'failed' && !s.ideas.final ? 'Try again' : 'Something like it';
  }

  /* What a failed ask says: by the server's own reason where it gave one. */
  function askFailed(status, got) {
    var why = got && got.error;
    if (!status) return TV.api.SILENT + ' Try again.';
    if (why === 'unavailable') return 'Ask isn’t available right now.';
    if (why === 'paused') return 'AI answers are paused until ' + ((got && got.resumes) || 'next month') + '. Search still works.';
    if (why === 'limit') return 'You’ve used all of today’s questions.';
    if (why === 'limit_everyone') return 'Everyone’s questions for today are used up.';
    if (why === 'busy') return 'Ask is busy right now. Try again in a moment.';
    if (why === 'running' || why === 'stopping') return 'Still answering your last question. Try again in a moment.';
    if (why === 'too_short') return 'Add a few more words to ask.';
    if (status === 429) return 'Too many questions. Wait a moment.';
    return 'Ask isn’t working right now. Try again.';
  }

  function askAi(s) {
    var q = s.q;
    if (q.length < FAR_MIN) { TV.toast('Type three letters or more first'); return; }
    if (s.ideas && s.ideas.state !== 'failed') return;
    var no = s.askNo += 1, tries = 0;
    function show(ideas) {
      s.ideas = ideas;
      s.held = false;
      showAsk(s);
      paint(s);
    }
    function failed(words, final) { show({ state: 'failed', list: [], said: words, final: Boolean(final) }); }
    var heard = TV.safe(function (status, got) {
      if (no !== s.askNo || now !== s) return;
      if ((status === 200 || status === 202) && got.status === 'running' && got.run_id) {
        if (tries >= ASK_TRIES) { failed('Ask is taking too long. Try again.'); return; }
        tries += 1;
        setTimeout(TV.safe(function () {
          if (no === s.askNo && now === s) TV.api.get('app/ask/' + encodeURIComponent(got.run_id), heard);
        }), ASK_EVERY_MS);
        return;
      }
      if (status === 200 && got.status !== 'failed') {
        var list = (got.owned || []).concat(got.others || []);
        if (!list.length) { failed('No ideas came back. Try other words.'); return; }
        s.fresh = true;
        show({ state: 'done', list: list });
      } else if (status === 200 && got.error !== 'unavailable' && got.error !== 'paused') failed('Ask couldn’t answer that. Try again.');
      else failed(askFailed(status, got), FINAL[got.error]);
    });
    show({ state: 'wait', list: [] });
    TV.api.post('app/ask', { q: q }, heard);
  }

  /* ── typing on a phone ── */

  /* `heard`: a phone has typed. */
  function phone(s, on, heard) {
    s.phoneOn = on;
    s.phoneHeard = on && Boolean(heard);
    if (!on) s.phoneSeen = false;
    s.phoneSaid.textContent = !on ? 'Type on a phone' : heard ? 'Stop typing on a phone' : 'Look at your phone…';
  }

  function askPhone(s) {
    var on = !s.phoneOn;
    var text = unsplit(s.field.value.slice(0, 200));
    // Till the stop is answered, a poll that finds no ask is the stop finishing, not the ask running out.
    if (!on) { s.stopping = true; clearTimeout(s.tell); TV.hush(HINT); }
    TV.api.post('search-ask', on ? { on: true, text: text } : { on: false }, function (status) {
      if (!on) s.stopping = false;
      if (now !== s) return;
      if (status !== 200) { TV.toast(status === 429 ? 'Too many tries. Wait a moment.' : trouble(status)); return; }
      // The phones start from the TV's own words, which stay till a phone types.
      if (on) {
        s.typed = text;
        if (idle()) TV.toast('Look at your phone, and type it there', false, HINT, PHONE_MS);
      }
      phone(s, on);
    });
  }

  /* Words typed here while phones are asked go to them, one request at a time, the newest last.
     `s.typed` is what the server holds: a phone's words brought by the poll are not sent back. */
  function tellSoon(s) {
    clearTimeout(s.tell);
    if (s.phoneOn) s.tell = setTimeout(TV.safe(function () { tellPhones(s); }), TELL_MS);
  }
  function tellPhones(s) {
    var text = unsplit(s.field.value.slice(0, 200));
    if (now !== s || !s.phoneOn || s.stopping || s.telling || text === s.typed) return;
    s.telling = true;
    TV.api.post('search-ask', { on: true, text: text, typed: true }, function (status) {
      s.telling = false;
      s.toldAt = window.MMTV && window.MMTV.pollsSent ? window.MMTV.pollsSent() : 0;
      if (status === 200) s.typed = text;
      if (status === 200 && unsplit(s.field.value.slice(0, 200)) !== text) tellPhones(s);
    });
  }

  /* What a phone typed, as tv.js's poll brings it: the `sent`th poll sent. */
  function polled(answer, sent) {
    var s = now;
    if (!answer || answer.state !== 'ready') return;
    var who = answer.viewer ? answer.viewer.id : null;
    // A poll sent before someone was chosen still names whoever watched then.
    if (who !== viewer && !switching && sent > chosenAt) watching(who);
    if (!s) return;
    if (s.phoneOn && !answer.search_asked) {
      if (s.stopping) return;
      // A poll that was in flight as the ask was made knows nothing of it yet.
      if (!s.phoneSeen) return;
      if (idle()) TV.toast(s.phoneHeard ? 'Typing on a phone timed out.' : 'No phone answered. Open mediaman on one paired with this TV.', false, HINT, NEWS_MS);
      phone(s, false);
      return;
    }
    if (s.phoneOn) s.phoneSeen = true;
    var text = answer.search_text;
    if (!s.phoneOn || typeof text !== 'string' || text === s.typed) return;
    // A poll sent before the TV's own words were answered may bring the words they replaced.
    if (s.telling || sent <= s.toldAt) return;
    s.typed = text;
    if (!s.phoneHeard) { TV.hush(HINT); phone(s, true, true); }
    if (text === s.field.value) return;
    s.field.value = text;
    changed(s);
  }

  /* ── what has come: the count on the tab, and a line at the foot ── */

  var checking = null, said = {}, badge = null, onTab = 0;

  /* Someone else watches, or the first one does. */
  function watching(who) {
    viewer = who;
    clear();
    if (who !== null) checkIn(FIRST_MS);
    if (now) returned(now);
  }
  /* Nothing of whoever watched before shows any more, nor what is still asked for them. */
  function clear() {
    turn += 1;
    asked = null;
    missed = 0;
    count(null);
    TV.hush(NEWS);
    if (now) paint(now);
  }
  /* people.js's: someone is being chosen; then who watches, once the server has them. */
  function change() {
    switching = true;
    clear();
  }
  function watch(who) {
    switching = false;
    chosenAt = window.MMTV.pollsSent();
    watching(who);
  }

  /* *n* titles are ready to watch. Where that is not known, the count goes but its room stays.
     With *whole* false some were left out of *n*, which then lowers nothing. */
  function count(n, whole) {
    var tab = document.getElementById('tva-search');
    if (whole === false && n < onTab) return;
    onTab = known(n) ? n : 0;
    if (!tab || !(n > 0) && !badge) return;
    if (n > 0) tab.setAttribute('aria-label', 'Find, ' + n + ' ready to watch');
    else tab.removeAttribute('aria-label');
    if (!known(n)) { badge.classList.add('is-out'); return; }
    if (!n) {
      if (badge.parentNode) badge.parentNode.removeChild(badge);
      badge = null;
    } else {
      if (!badge) badge = tab.appendChild(element('span', 'tva-n'));
      badge.classList.remove('is-out');
      if (badge.textContent === String(n)) return;
      badge.textContent = String(n);
    }
    // The shape that draws the focus on the tabs follows this one's size as its class is set.
    tab.className = tab.className;
  }

  function checkIn(ms) {
    clearTimeout(checking);
    checking = setTimeout(TV.safe(check), ms);
  }
  function check() {
    checkIn(CHECK_MS);
    var mine = turn, top = TV.screen.top();
    if (viewer === null || switching || !idle() || !top || top === 'who' || top === 'wait') return;
    TV.api.get('app/arrived', function (status, got) {
      if (status !== 200 || mine !== turn || !Array.isArray(got.ready)) return;
      count(got.ready.length, got.ready_complete);
      var news = newsOf(got.ready);
      if (!news.length) return;
      // The list on the screen takes it in first, and may show it.
      if (now && !now.q && TV.screen.top() === 'search') {
        TV.api.get('app/asked', function (code, all) {
          if (mine !== turn) return;
          if (code === 200 && Array.isArray(all.way)) { takeAsked(all); if (now) paint(now); }
          tellNews(news);
        });
      } else tellNews(news);
    });
  }

  function stored(key) {
    try {
      var kept = JSON.parse(localStorage.getItem(key) || '[]');
      return Array.isArray(kept) ? kept : [];
    } catch (e) { return []; }
  }
  function saidOf() {
    var key = SAID + viewer;
    if (!said[key]) said[key] = stored(key);
    return said[key];
  }
  function note(names) {
    var key = SAID + viewer;
    said[key] = names.concat(saidOf().filter(function (name) { return names.indexOf(name) < 0; })).slice(0, SAID_MOST);
    try { localStorage.setItem(key, JSON.stringify(said[key])); } catch (e) { /* Told again the next time the app opens. */ }
  }
  /* What a card is said once each by: the names the server gives it, as `ready_cards` says. */
  function namesOf(card) { return Object.keys(card.arrivals || {}); }
  function unsaid(card) {
    var old = saidOf();
    return namesOf(card).filter(function (name) { return old.indexOf(name) < 0; });
  }
  /* The cards with something to say. One an older page told of is noted whole, and not said again. */
  function newsOf(ready) {
    var before = stored(TOLD + viewer), quiet = [];
    var news = ready.filter(function (card) {
      if (!card) return false;
      var fresh = unsaid(card);
      if (fresh.length < namesOf(card).length || before.indexOf(String(card.arrival)) < 0) return fresh.length > 0;
      quiet = quiet.concat(fresh);
      return false;
    });
    if (quiet.length) note(quiet);
    return news;
  }
  /* The season to name of what is not yet said of *card*: `new_season` where that is part of it. */
  function seasonSaid(card) {
    var seasons = unsaid(card).map(function (name) { return card.arrivals[name]; }).filter(known);
    return seasons.indexOf(card.new_season) >= 0 ? card.new_season : seasons[0];
  }

  /* Each is told of once, on this TV and to this person: never over a film, nor where the screen
     shows it already. */
  function tellNews(news) {
    if (!idle()) return;
    var found = news.map(function (card) { return { card: card, season: seasonSaid(card) }; });
    note([].concat.apply([], news.map(namesOf)));
    found = found.filter(function (one) { return !shows(one.card); });
    if (!found.length) return;
    var first = found[0].card, season = found[0].season, line = element('span'), name = String(first.title || '');
    if (first.poster) {
      var img = line.appendChild(element('img'));
      img.setAttribute('alt', '');
      img.onerror = function () { if (img.parentNode) img.parentNode.removeChild(img); };
      img.src = String(first.poster);
    }
    icon(line, 'i-check');
    line.appendChild(element('b', '', name.length > 44 ? name.slice(0, 42) + '…' : name));
    line.appendChild(document.createTextNode(found.length > 1 ? ' and ' + (found.length - 1) + ' more are ready'
      : known(season) ? ': ' + seasonIs(season) + ' ready' : ' is ready'));
    TV.toast(line, false, NEWS, NEWS_MS);
  }

  /* Whether the screen shows that *card* is ready: its own page, or the list, with its row in sight. */
  function shows(card) {
    if (TV.screen.top() === 'title') return TV.detail.showing(card.ref) || TV.detail.showing('tmdb-' + card.key);
    var node = now && TV.screen.top() === 'search' && now.nodes['title ' + idOf(card)], e = node && node.mmEntry;
    return Boolean(e) && e.y >= now.up && e.y + ROW <= now.up + VIEW;
  }

  TV.asked = { count: function (n, whole) { if (!switching) count(n, whole); }, change: change, watch: watch };

  /* ── the screen ── */

  /* The words as they stand in the field, over it. */
  function write(s) {
    var value = s.field.value, line = s.words;
    line.textContent = '';
    line.appendChild(document.createTextNode(value));
    line.appendChild(element('i'));
    if (!value) line.appendChild(element('em', '', 'Film or show'));
    s.said.classList[value && line.offsetWidth > s.said.offsetWidth ? 'add' : 'remove']('is-end');
  }

  function type(s, what) {
    var value = s.field.value;
    if (what === 'delete') value = unsplit(value.slice(0, -1));
    // A space first, or a second one, looks for nothing more.
    else if (what === ' ' && (!value || / $/.test(value))) return;
    else if (value.length < 200) value += what;
    s.field.value = value;
    changed(s);
  }

  /* One of the two buttons under the letters. */
  function pill(s, left, glyph, className, go) {
    var line = TV.focus.row(left.appendChild(element('div', 'tv-f-alt' + className)), { beyond: fromLeft });
    var made = line.appendChild(element('button', 'tv-f-pill'));
    made.setAttribute('type', 'button');
    made.setAttribute('data-f', '');
    icon(made, glyph);
    made.onclick = TV.safe(function () { go(s); });
    return made;
  }

  function draw(el, args) {
    var s = { el: el, args: args, q: '', seq: 0, whole: 0, rest: null, slowly: null, tick: null, tell: null, telling: false, toldAt: 0,
      phoneOn: false, phoneSeen: false, phoneHeard: false, stopping: false, typed: null, askNo: 0, ideas: null, fresh: false,
      library: [], more: [], near: 'done', far: 'short', slow: false, status: 0, trying: false, from: { outage: null, setup: '' },
      nodes: {}, all: [], total: 0, up: 0, held: false, last: null, key: null, on: null };
    now = s;
    // Its own box: the shell moves the screen in by the screen's own class.
    var page = el.appendChild(element('div', 'tv-search'));
    var left = s.left = page.appendChild(element('div', 'tv-f-left'));
    var line = TV.focus.row(left.appendChild(element('div', 'tv-f-field')), { beyond: fromLeft });
    var field = s.field = document.createElement('input');
    var attrs = { type: 'search', inputmode: 'none', autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off',
      spellcheck: 'false', enterkeyhint: 'search', maxlength: '200', placeholder: 'Film or show', 'aria-label': 'Film or show', 'data-f': '' };
    for (var name in attrs) if (attrs.hasOwnProperty(name)) field.setAttribute(name, attrs[name]);
    line.appendChild(field);
    icon(line, 'i-magnifying-glass');
    s.said = line.appendChild(element('div', 'tv-f-said'));
    s.said.setAttribute('aria-hidden', 'true');
    s.words = s.said.appendChild(element('span'));
    // OK on the field gives it the browser's focus, where the remote's microphone types.
    field.onclick = TV.safe(function () { if (field.focus) field.focus(); });
    var edited = TV.safe(function () { changed(s); });
    field.addEventListener('input', edited, false);
    field.addEventListener('search', edited, false);
    var board = TV.keyboard(left, function (what) { type(s, what); }, fromLeft);
    s.phone = pill(s, left, 'i-phone', '', askPhone);
    s.phoneSaid = s.phone.appendChild(element('span'));
    s.ask = pill(s, left, 'i-sparkles', ' is-ask', askAi);
    s.askSaid = s.ask.appendChild(element('span'));
    phone(s, false);

    s.list = TV.focus.row(page.appendChild(element('div', 'tv-f-view')).appendChild(element('div', 'tv-f-list')), {
      vertical: true,
      beyond: fromList,
      onFocus: function (item, at, how) {
        s.on = item;
        s.last = item.mmEntry.key;
        // A list moved under a pointer would bring another row under it.
        s.held = how === 'pointer';
        if (!s.held) lift(s, wanted(s));
      },
    });
    left.mmFocused = function (item, how) {
      s.key = s.on = item;
      if (how !== 'pointer') { s.held = false; lift(s, wanted(s)); }
    };
    var rows = left.querySelectorAll('.tv-row');
    for (var i = 0; i < rows.length; i++) rows[i].mmRow.onFocus = function (item, at, how) { left.mmFocused(item, how); };

    s.key = board.querySelector('[data-f]');
    field.value = args.q || '';
    write(s);
    showAsk(s);
    if (query(s)) changed(s); else paint(s);
    // On the first letter: the list is one press from it, and from the letter before it is typed.
    TV.focus.to(s.key);
    readAsked(s);
    if (can === null) {
      can = {};
      TV.api.get('me', function (status, got) {
        if (status !== 200) { can = null; return; }
        can = got.capabilities || {};
        if (now) showAsk(now);
      });
    }
  }

  /* Enter in the field: the whole search at once, beyond the library too, and the field let go. */
  function submit(s) {
    if (s.field.blur) s.field.blur();
    if (s.far !== 'wait') return;
    clearTimeout(s.rest);
    find(s, false);
  }

  function letGo(s) {
    if (document.activeElement === s.field && s.field.blur) s.field.blur();
  }

  function key(what, e) {
    var s = now, at = TV.focus.current();
    if (!s) return false;
    // A keyboard's Backspace with letters to take is no Back: the listener below takes one.
    if (what === 'back' && e && e.key === 'Backspace' && s.field.value) return true;
    if (what === 'left' || what === 'right' || what === 'up' || what === 'down') letGo(s);
    // Held, OK on Delete takes one letter after another.
    if (what === 'ok' && e && e.repeat && at && at.mmPress === 'delete') { type(s, 'delete'); return true; }
    if ((what === 'play' || what === 'playpause') && within(at, s.list) && at.mmCard && at.mmCard.rating_key) { TV.play(at.mmCard); return true; }
    return false;
  }

  /* Enter in the field submits. The shell's own key handler stops the key before the field is reached,
     so it is heard here, on the document, as the shell hears it. */
  document.addEventListener('keydown', TV.safe(function (e) {
    var s = now;
    if (!s || e.keyCode !== 13 || e.target !== s.field) return;
    if (e.preventDefault) e.preventDefault();
    submit(s);
  }), true);

  /* A keyboard plugged into the TV types as the on-screen one does. Arrows, Enter and Escape keep
     their meanings, and Backspace with nothing to delete is still Back. While a film plays the shell
     is hidden and the player must keep Space and Backspace. */
  document.addEventListener('keydown', TV.safe(function (e) {
    var s = now;
    if (!s || TV.screen.top() !== 'search' || window.MMTV.mode() !== 'idle' || e.target === s.field || e.isComposing) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var typed = e.key === 'Backspace' ? 'delete' : typeof e.key === 'string' && e.key.length === 1 ? e.key : null;
    if (!typed || (typed === 'delete' && !s.field.value)) return;
    if (e.preventDefault) e.preventDefault();
    if (e.stopImmediatePropagation) e.stopImmediatePropagation();
    type(s, typed);
  }), true);

  TV.screen.add('search', {
    draw: draw,
    key: key,
    bare: true,
    beyond: function (dir) { return now && (dir === 'left' || dir === 'right') ? landing(now) : null; },
    // Back first lets go of the field, as a TV's own keyboard would close, then stops asking the
    // phones; only then does it leave Find.
    back: function () {
      var s = now;
      if (!s) return false;
      if (document.activeElement === s.field) { s.field.blur(); return true; }
      if (!s.phoneOn) return false;
      TV.hush(HINT);
      phone(s, false);
      TV.api.post('search-ask', { on: false });
      return true;
    },
    shown: function () { if (now) returned(now); },
    /* A row up or down for a pointer resting at the top or foot; the focus comes to a row that shows
       where its own went out of sight. */
    scroll: function (dir) {
      var s = now;
      if (!s) return false;
      var end = furthest(s), to = null, i;
      for (i = 0; i < s.all.length; i++) {
        var y = Math.min(end, s.all[i].y);
        if (dir > 0 ? y > s.up && to === null : y < s.up) to = y;
      }
      if (to === null) return false;
      s.held = true;
      lift(s, to);
      var at = TV.focus.current(), rows = rowsOf(s);
      if (!within(at, s.list) || (at.mmEntry.y >= to && at.mmEntry.y + ROW <= to + VIEW)) return true;
      if (dir < 0) rows.reverse();
      for (i = 0; i < rows.length; i++) {
        var top = rows[i].mmEntry.y;
        if (top >= to && top + ROW <= to + VIEW) { TV.focus.to(rows[i], 'pointer'); break; }
      }
      return true;
    },
    leave: function () {
      var s = now;
      now = null;
      if (!s) return;
      clearTimeout(s.rest);
      clearTimeout(s.slowly);
      clearTimeout(s.tell);
      clearTimeout(s.tick);
      if (s.phoneOn) { TV.hush(HINT); TV.api.post('search-ask', { on: false }); }
    },
  });

  if (window.MMTV && window.MMTV.onPoll) window.MMTV.onPoll(TV.safe(polled));
  // A film is never spoken over: a line that is up goes as it takes the screen, whoever started it,
  // and what came meanwhile is told once it is left.
  if (window.MMTV && window.MMTV.onMode) {
    window.MMTV.onMode(TV.safe(function (mode) {
      if (mode === 'idle') return;
      TV.hush(NEWS, true);
      TV.hush(HINT, true);
    }));
  }
  if (window.MMTV && window.MMTV.onPlayEnd) {
    window.MMTV.onPlayEnd(TV.safe(function () {
      checkIn(AFTER_MS);
      setTimeout(TV.safe(function () { if (now && TV.screen.top() === 'search' && idle()) returned(now); }), AFTER_MS);
    }));
  }
  document.addEventListener('visibilitychange', TV.safe(function () { if (!document.hidden) checkIn(0); }), false);
})();
