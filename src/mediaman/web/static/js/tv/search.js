/**
 * Search: the field, the on-screen keyboard (keyboard.js), live results and the AI row.
 *
 * The field is a real <input> so the remote's own microphone can dictate into it; it takes the
 * browser's focus only when OK is pressed on it, so arrowing past never opens a TV's own keyboard.
 * Each change asks the library at once, and TMDB too once typing rests. "Type on your phone" asks
 * the TV's phones for the words, which come back on tv.js's poll as search_text; words typed here
 * meanwhile go to the phones' box.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var REST_MS = 600;       // typing at rest this long asks TMDB too
  var FAR_MIN = 3;         // and only for a query of so many characters
  var ASK_EVERY_MS = 1500; // an AI answer in the making is asked after again
  var ASK_TRIES = 40;
  var MOST = 20;           // cards a row holds, so that a weak TV keeps few alive
  var CARD_PX = 264;       // a card and its margin
  var SEEN_PX = 866;       // of the results, what the stage shows below their top
  var UNDER_BAR_PX = 90;   // a row brought up stops this far down, clear of the top bar's shade
  var FADE_MS = 250;       // as long as tv-search.css's fade of what goes
  var SLOW_MS = 300;       // an answer longer in coming than this says "Searching…"
  var TELL_MS = 300;       // typing here at rest this long, while phones are asked, shows them the words
  var HEADINGS = { library: 'In your library', elsewhere: 'Not in your library' };

  var can = null;          // what this TV may do (GET me): {ai: bool}, once known
  var now = null;          // the search screen as it is drawn
  var viewer = null;       // who watches, by id, as tv.js's poll says
  var kept = null;         // the last search, its words and rows, which Search opens on again for the same viewer

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function within(node, box) { return Boolean(node) && box.contains(node); }

  /* ── a row of cards ── */

  /* `box`: the row the card is in, whose cards open nothing once it is out of date. */
  function cardOf(c, box) {
    var button = element('button', 'tv-sc');
    button.mmRef = c.ref;
    button.setAttribute('type', 'button');
    button.setAttribute('data-f', '');
    var pic = TV.rows.standIn(button.appendChild(element('span', 'tv-sc-pic')), c.title || '', c.kind === 'show');
    pic.appendChild(element('span', 'tv-sc-alt', c.title || ''));
    // Where the picture is missing, the title stands in its place, and is not said again under it.
    if (!c.poster) pic.classList.add('is-none');
    else {
      var img = document.createElement('img');
      img.setAttribute('alt', '');
      img.onerror = function () {
        if (img.parentNode) img.parentNode.removeChild(img);
        pic.classList.add('is-none');
      };
      img.src = c.poster;
      pic.appendChild(img);
    }
    if (TV.rows.coming(c)) pic.appendChild(element('span', 'tv-sc-tag', TV.rows.coming(c)));
    button.appendChild(element('span', 'tv-sc-t', c.title || ''));
    if (c.year) button.appendChild(element('span', 'tv-sc-y', String(c.year)));
    button.onclick = TV.safe(function () {
      if (!box.classList.contains('is-stale')) TV.screen.push('title', { ref: c.ref, kind: c.kind });
    });
    return button;
  }

  function keyOf(heading, cards) {
    var refs = [heading];
    for (var i = 0; i < cards.length && i < MOST; i++) refs.push(cards[i].ref);
    return refs.join('\n');
  }

  /* The results' row `id` shows `cards` under `heading`, or goes where there are none. The same
     cards again leave the row as it is; new ones keep the focus on the card it was on, or in its place. */
  function row(s, id, heading, cards) {
    var was = s.rows[id];
    var has = Boolean(cards && cards.length);
    if (was && has && was.key === keyOf(heading, cards)) { was.box.classList.remove('is-stale'); return; }
    var at = TV.focus.current();
    var focused = was && within(at, was.box);
    if (was) { leave(was.box, was.box.offsetTop || 0); delete s.rows[id]; }
    if (!has) { if (focused) toNearest(s); return; }
    var box = element('section', 'tv-sr');
    box.appendChild(element('h2', 'tv-sr-h', heading));
    var track = element('div', 'tv-sr-track');
    box.appendChild(track);
    TV.focus.row(track, {
      onFocus: function (item, at, how) {
        // A row or a page moved under a pointer would bring something else under it.
        if (how === 'pointer') return;
        var x = -Math.max(0, at - 2) * CARD_PX;
        track.style.webkitTransform = track.style.transform = 'translateX(' + x + 'px)';
        lift(s, box);
      },
    });
    for (var i = 0; i < cards.length && i < MOST; i++) track.appendChild(cardOf(cards[i], box));
    if (was) track.style.webkitTransform = track.style.transform = was.track.style.transform || '';
    // In a fixed order: what was asked of the AI, the library, then the rest.
    var after = null, order = ['ask', 'library', 'elsewhere'];
    for (var j = order.indexOf(id) + 1; j < order.length && !after; j++) after = s.rows[order[j]] ? s.rows[order[j]].box : null;
    s.right.insertBefore(box, after);
    s.rows[id] = { box: box, track: track, key: keyOf(heading, cards), heading: heading, cards: cards };
    if (focused) TV.focus.to(sameCard(track, at.mmRef, indexIn(was.track, at)));
  }

  /* `box` fades out where it stands, out of the flow and out of the focus's reach, as what replaces it comes in. */
  function leave(box, top) {
    var cards = box.querySelectorAll('[data-f]');
    for (var i = 0; i < cards.length; i++) cards[i].removeAttribute('data-f');
    box.style.top = top + 'px';
    box.className += ' is-leaving';
    setTimeout(function () { if (box.parentNode) box.parentNode.removeChild(box); }, FADE_MS);
  }

  function indexIn(track, card) {
    var all = track.querySelectorAll('[data-f]');
    for (var i = 0; i < all.length; i++) if (all[i] === card) return i;
    return 0;
  }

  /* The card for `ref` in `track`, else the one in place `at`, or the last. */
  function sameCard(track, ref, at) {
    var all = track.querySelectorAll('[data-f]');
    for (var i = 0; i < all.length; i++) if (all[i].mmRef === ref) return all[i];
    return all[Math.min(at, all.length - 1)];
  }

  /* The rows of an earlier search: dimmed, and opening nothing, till this search's answer comes. */
  function stale(s, id) {
    if (s.rows[id]) s.rows[id].box.classList.add('is-stale');
  }
  function anyStale(s) {
    for (var id in s.rows) if (s.rows.hasOwnProperty(id) && s.rows[id].box.classList.contains('is-stale')) return true;
    return false;
  }
  function dropStale(s) {
    for (var id in HEADINGS) if (HEADINGS.hasOwnProperty(id) && s.rows[id] && s.rows[id].box.classList.contains('is-stale')) row(s, id, '', null);
  }

  /* The results scroll up as the focus goes down them: a row that would not show whole comes to their top.
     No `box`: back to their top. */
  function lift(s, box) {
    var top = box ? box.offsetTop || 0 : 0;
    var y = box && top + (box.offsetHeight || 0) > SEEN_PX ? Math.max(0, top - UNDER_BAR_PX) : 0;
    s.right.style.webkitTransform = s.right.style.transform = y ? 'translateY(' + -y + 'px)' : '';
    // What has scrolled up under the top bar goes, rather than show cut off.
    var kids = s.right.children;
    for (var i = 0; i < kids.length; i++) {
      var past = y > 0 && (kids[i].offsetTop || 0) < y;
      if (past) kids[i].classList.add('is-past'); else kids[i].classList.remove('is-past');
    }
  }

  /* The focus in the results, as they change, goes to the first left, or back to the keys. */
  function toNearest(s) {
    TV.focus.to(firstRight(s) || s.lastLeft || s.field);
  }

  function firstRight(s) {
    var all = s.right.querySelectorAll('[data-f]');
    for (var i = 0; i < all.length; i++) if (all[i].getAttribute('hidden') === null) return all[i];
    return null;
  }

  /* The note says `text`, or goes: a copy of it fades out where it stood, so that the rows do not move as it goes. */
  function say(s, text) {
    var note = s.note;
    if (!text && note.getAttribute('hidden') === null) {
      var top = note.offsetTop || 0;
      var copy = element('p', note.className, note.textContent);
      s.right.insertBefore(copy, note);
      leave(copy, top);
    }
    note.classList.remove('is-stale');
    note.textContent = text || '';
    if (text) note.removeAttribute('hidden'); else note.setAttribute('hidden', '');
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

  function changed(s) {
    var q = query(s);
    s.args.q = s.field.value;
    clearTimeout(s.rest);
    s.seq += 1;
    s.asked = null;
    row(s, 'ask', '', null);
    showAsk(s, q);
    tellSoon(s);
    if (!q) {
      row(s, 'library', '', null);
      row(s, 'elsewhere', '', null);
      say(s, 'Find films and shows, in your library and beyond.');
      return;
    }
    // What is shown was found for other words: dimmed till the answer, and gone where none will come.
    stale(s, 'library');
    if (q.length >= FAR_MIN) stale(s, 'elsewhere'); else row(s, 'elsewhere', '', null);
    // What the note said was for other words: dimmed with the rows, till this search's answer.
    s.note.classList.add('is-stale');
    var seq = s.seq;
    find(s, q, seq, true);
    if (q.length >= FAR_MIN) s.rest = setTimeout(TV.safe(function () { find(s, q, seq, false); }), REST_MS);
  }

  /* `near`: the library alone, as each key is typed. `quiet`: what is shown is this search's own. */
  function find(s, q, seq, near, quiet) {
    var answered = false;
    if (!quiet) setTimeout(TV.safe(function () { if (!answered && seq === s.seq && now === s) say(s, 'Searching…'); }), SLOW_MS);
    TV.api.get('app/search?q=' + encodeURIComponent(q) + (near ? '&only=library' : ''), function (status, got) {
      answered = true;
      // The whole answer, come first, is not undone by the library's alone.
      if (seq !== s.seq || now !== s || (near && s.whole === seq)) return;
      if (status !== 200) {
        dropStale(s);
        say(s, status === 429 ? 'Too many searches. Wait a moment.' : 'Can’t search right now. Check the connection and try again.');
        return;
      }
      if (!near) s.whole = seq;
      row(s, 'library', HEADINGS.library, got.library);
      if (!near) row(s, 'elsewhere', HEADINGS.elsewhere, got.elsewhere);
      var none = !(got.library && got.library.length) && !(got.elsewhere && got.elsewhere.length);
      var down = !near && got.elsewhere_failed === true;
      if (down) say(s, none ? 'Can’t reach the film database right now. Try again in a moment.' : 'The film database can’t be reached, so only your library is shown.');
      else if (none && (!near || q.length < FAR_MIN)) say(s, 'Nothing found for “' + q + '”.');
      // The library's nothing, with the whole answer to come, leaves the note as it is: it may say as much again.
      else if (!anyStale(s) && !(near && none && q.length >= FAR_MIN)) say(s, '');
    });
  }

  /* The AI row: "Ask: <the words>", where this TV may ask. */
  function showAsk(s, q) {
    var on = Boolean(can && can.ai) && q.length >= FAR_MIN;
    busy(s, false);
    if (on) {
      s.askWords.textContent = '“' + q + '”';
      s.ask.removeAttribute('hidden');
    } else if (s.ask.getAttribute('hidden') === null) {
      var focused = within(TV.focus.current(), s.askRow);
      s.ask.setAttribute('hidden', '');
      if (focused) toNearest(s);
    }
  }

  function busy(s, on) {
    if (on) s.ask.classList.add('is-busy'); else s.ask.classList.remove('is-busy');
    s.askLead.textContent = on ? 'Asking…' : 'Ask:';
  }

  /* What a failed ask says: by the server's own reason where it gave one. */
  function askFailed(status, got) {
    var why = got && got.error;
    if (!status) return 'Can’t reach mediaman. Try again.';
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

  /* Back stops an ask in flight: whatever it brings is shown to no one. */
  function stopAsk(s) {
    s.askNo += 1;
    s.asked = null;
    busy(s, false);
  }

  function askAi(s) {
    var q = query(s);
    if (!q || s.asked === q) return;
    var seq = s.seq, no = s.askNo += 1;
    s.asked = q;
    busy(s, true);
    var tries = 0;
    var heard = TV.safe(function (status, got) {
      if (seq !== s.seq || no !== s.askNo || now !== s) return;
      if ((status === 200 || status === 202) && got.status === 'running' && got.run_id) {
        if (tries >= ASK_TRIES) { stopAsk(s); TV.toast('Ask is taking too long. Try again.'); return; }
        tries += 1;
        setTimeout(TV.safe(function () {
          if (seq === s.seq && no === s.askNo && now === s) TV.api.get('app/ask/' + encodeURIComponent(got.run_id), heard);
        }), ASK_EVERY_MS);
        return;
      }
      busy(s, false);
      var cards = status === 200 ? (got.owned || []).concat(got.others || []) : [];
      if (status !== 200 || got.status === 'failed' || !cards.length) {
        s.asked = null;
        if (status === 200 && got.status !== 'failed') TV.toast('No ideas for that. Try other words.');
        else TV.toast(status === 200 && got.error !== 'unavailable' && got.error !== 'paused' ? 'Ask couldn’t answer that. Try again.' : askFailed(status, got));
        return;
      }
      say(s, '');
      row(s, 'ask', 'Ideas for “' + q + '”', cards);
      var first = s.rows.ask.track.querySelector('[data-f]');
      if (within(TV.focus.current(), s.askRow)) TV.focus.to(first);
    });
    TV.api.post('app/ask', { q: q }, heard);
  }

  /* ── typing on a phone ── */

  function phone(s, on) {
    s.phoneOn = on;
    s.phoneSeen = false;
    s.phone.textContent = on ? 'Stop typing on your phone' : 'Type on your phone';
    // In the hint's own line, so that nothing on the screen moves.
    s.hint.textContent = on ? 'Type in mediaman on a phone paired with this TV' : 'Hold the mic button on your remote and speak';
  }

  function askPhone(s) {
    var on = !s.phoneOn;
    var text = unsplit(s.field.value.slice(0, 200));
    // Till the stop is answered, a poll that finds no ask is the stop finishing, not the ask running out.
    if (!on) { s.stopping = true; clearTimeout(s.tell); }
    TV.api.post('search-ask', on ? { on: true, text: text } : { on: false }, function (status) {
      if (!on) s.stopping = false;
      if (now !== s) return;
      // The phones start from the TV's own words, which stay till a phone types.
      if (status === 200 && on) s.typed = text;
      if (status === 200) phone(s, on);
      else TV.toast(status === 429 ? 'Too many tries. Wait a moment.' : 'Can’t reach mediaman. Try again.');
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
    if (answer && answer.state === 'ready') viewer = answer.viewer ? answer.viewer.id : null;
    if (!s || !answer || answer.state !== 'ready') return;
    if (s.phoneOn && !answer.search_asked) {
      if (s.stopping) return;
      // A poll that was in flight as the ask was made knows nothing of it yet.
      if (!s.phoneSeen) return;
      phone(s, false);
      TV.toast('Typing on your phone timed out.');
      return;
    }
    if (s.phoneOn) s.phoneSeen = true;
    var text = answer.search_text;
    if (!s.phoneOn || typeof text !== 'string' || text === s.typed) return;
    // A poll sent before the TV's own words were answered may bring the words they replaced.
    if (s.telling || sent <= s.toldAt) return;
    s.typed = text;
    if (text === s.field.value) return;
    s.field.value = text;
    changed(s);
  }

  /* ── the screen ── */

  function type(s, what) {
    var value = s.field.value;
    if (what === 'delete') value = unsplit(value.slice(0, -1));
    else if (what === 'clear') value = '';
    else value += what;
    s.field.value = value;
    changed(s);
  }

  function draw(el, args) {
    var s = { el: el, args: args, rows: {}, seq: 0, rest: null, tell: null, telling: false, toldAt: 0, asked: null, phoneOn: false, phoneSeen: false, typed: null, lastLeft: null, askNo: 0 };
    now = s;
    // Its own box: the shell moves the screen in by the screen's own class.
    var page = el.appendChild(element('div', 'tv-search'));
    var left = s.left = page.appendChild(element('div', 'tv-s-left'));
    var line = TV.focus.row(left.appendChild(element('div', 'tv-s-field')));
    var field = s.field = document.createElement('input');
    var attrs = { type: 'search', inputmode: 'none', autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off',
      spellcheck: 'false', enterkeyhint: 'search', maxlength: '200', placeholder: 'Search', 'aria-label': 'Search', 'data-f': '' };
    for (var name in attrs) if (attrs.hasOwnProperty(name)) field.setAttribute(name, attrs[name]);
    line.appendChild(field);
    // OK on the field gives it the browser's focus, where the remote's microphone types.
    field.onclick = TV.safe(function () { if (field.focus) field.focus(); });
    var edited = TV.safe(function () { changed(s); });
    field.addEventListener('input', edited, false);
    field.addEventListener('search', edited, false);
    s.hint = left.appendChild(element('p', 'tv-s-hint'));
    TV.keyboard(left, function (what) { type(s, what); });
    var alt = TV.focus.row(left.appendChild(element('div', 'tv-s-alt')));
    s.phone = alt.appendChild(element('button', 'tv-s-btn'));
    s.phone.setAttribute('type', 'button');
    s.phone.setAttribute('data-f', '');
    s.phone.onclick = TV.safe(function () { askPhone(s); });

    var side = page.appendChild(element('div', 'tv-s-right'));
    var right = s.right = side.appendChild(element('div', 'tv-s-results'));
    phone(s, false);
    s.note = right.appendChild(element('p', 'tv-s-note'));
    s.askRow = TV.focus.row(right.appendChild(element('div', 'tv-ask-row')), { onFocus: function (item, at, how) { if (how !== 'pointer') lift(s, s.askRow); } });
    var ask = s.ask = s.askRow.appendChild(element('button', 'tv-ask'));
    ask.setAttribute('type', 'button');
    ask.setAttribute('data-f', '');
    s.askLead = ask.appendChild(element('span', 'tv-ask-lead', 'Ask:'));
    s.askWords = ask.appendChild(element('span', 'tv-ask-q'));
    ask.onclick = TV.safe(function () { askAi(s); });

    // Opened anew, not put back by a reload: on the last search of the same viewer.
    var back = !('q' in args) && kept && kept.who === viewer ? kept : null;
    field.value = back ? back.q : args.q || '';
    if (back && query(s)) restore(s, back); else changed(s);
    // Search opens on its field, wherever it was asked from; a reload's own place comes after.
    TV.focus.to(field);
    if (can === null) {
      can = {};
      TV.api.get('me', function (status, got) {
        if (status !== 200) { can = null; return; }
        can = got.capabilities || {};
        if (now) showAsk(now, query(now));
      });
    }
  }

  /* The last search's rows at once, then asked anew, which leaves them be where nothing changed. */
  function restore(s, back) {
    var q = query(s);
    s.args.q = s.field.value;
    showAsk(s, q);
    var ids = ['ask', 'library', 'elsewhere'];
    for (var i = 0; i < ids.length; i++) if (back.rows[ids[i]]) row(s, ids[i], back.rows[ids[i]].heading, back.rows[ids[i]].cards);
    s.seq += 1;
    find(s, q, s.seq, q.length < FAR_MIN, true);
  }

  /* Enter in the field: the whole search at once, TMDB too, and the field let go. */
  function submit(s) {
    var q = query(s);
    clearTimeout(s.rest);
    if (s.field.blur) s.field.blur();
    if (q) find(s, q, s.seq, false);
  }

  function letGo(s) {
    if (document.activeElement === s.field && s.field.blur) s.field.blur();
  }

  /* Left and right cross between the keys and the results; up and down keep to their side. */
  function key(what) {
    var s = now;
    if (!s) return false;
    if (what === 'left' || what === 'right' || what === 'up' || what === 'down') letGo(s);
    var at = TV.focus.current();
    if (!at) return false;
    var line = at.parentNode, items = line.querySelectorAll('[data-f]');
    var onLeft = within(at, s.left), onRight = within(at, s.right);
    if (onLeft) s.lastLeft = at;
    if (onLeft && what === 'right' && items[items.length - 1] === at) {
      var first = firstRight(s);
      if (first) TV.focus.to(first);
      return true;
    }
    if (onLeft && what === 'down' && within(at, s.phone.parentNode)) return true;
    if (onRight && what === 'left' && items[0] === at) { TV.focus.to(s.lastLeft || s.field); return true; }
    if (onRight && what === 'up' && firstRight(s) && line === firstRight(s).parentNode) {
      TV.focus.to(document.getElementById('tva-search'));
      return true;
    }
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
     their meanings, and Backspace with nothing to delete is still Back. The shell's own handler
     would take a letter for nothing and Backspace for Back, so what types is kept from it. Registered
     at script time, so it runs before the shell's handler, which is added in start(); while a film
     plays the shell is hidden and the player must keep Space and Backspace. */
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
    // Back first lets go of the field, as a TV's own keyboard would close; from the results it
    // comes to the field, the words kept; only then does it leave Search.
    back: function () {
      var s = now;
      if (!s) return false;
      if (s.ask.classList.contains('is-busy')) { stopAsk(s); return true; }
      if (document.activeElement === s.field) { s.field.blur(); return true; }
      if (!within(TV.focus.current(), s.right)) return false;
      lift(s, null);
      TV.focus.to(s.field);
      return true;
    },
    leave: function () {
      var s = now;
      now = null;
      if (!s) return;
      var rows = {};
      for (var id in s.rows) {
        if (s.rows.hasOwnProperty(id) && !s.rows[id].box.classList.contains('is-stale')) rows[id] = { heading: s.rows[id].heading, cards: s.rows[id].cards };
      }
      kept = { who: viewer, q: s.field.value, rows: rows };
      clearTimeout(s.rest);
      clearTimeout(s.tell);
      if (s.phoneOn) TV.api.post('search-ask', { on: false });
    },
  });

  if (window.MMTV && window.MMTV.onPoll) window.MMTV.onPoll(TV.safe(polled));
})();
