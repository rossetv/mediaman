/**
 * Search: the field, the on-screen keyboard (keyboard.js), live results and the AI row.
 *
 * The field is a real <input> so the remote's own microphone can dictate into it; it takes the
 * browser's focus only when OK is pressed on it, so arrowing past never opens a TV's own keyboard.
 * Each change asks the library at once, and TMDB too once typing rests. "Type on your phone" asks
 * the TV's phones for the words, which come back on tv.js's poll as search_text.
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

  var can = null;          // what this TV may do (GET me): {ai: bool}, once known
  var now = null;          // the search screen as it is drawn

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function within(node, box) { return Boolean(node) && box.contains(node); }

  /* ── a row of cards ── */

  function cardOf(c) {
    var button = element('button', 'tv-sc');
    button.setAttribute('type', 'button');
    button.setAttribute('data-f', '');
    var pic = button.appendChild(element('span', 'tv-sc-pic'));
    pic.appendChild(element('span', 'tv-sc-alt', c.title || ''));
    if (c.poster) {
      var img = document.createElement('img');
      img.setAttribute('alt', '');
      img.onerror = function () { if (img.parentNode) img.parentNode.removeChild(img); };
      img.src = c.poster;
      pic.appendChild(img);
    }
    if (c.state === 'downloading') pic.appendChild(element('span', 'tv-sc-tag', 'Downloading'));
    button.appendChild(element('span', 'tv-sc-t', c.title || ''));
    if (c.year) button.appendChild(element('span', 'tv-sc-y', String(c.year)));
    button.onclick = TV.safe(function () { TV.screen.push('title', { ref: c.ref, kind: c.kind }); });
    return button;
  }

  /* The results' row `id` shows `cards` under `heading`, or goes where there are none. */
  function row(s, id, heading, cards) {
    var was = s.rows[id];
    var focused = was && within(TV.focus.current(), was.box);
    if (was) { s.right.removeChild(was.box); delete s.rows[id]; }
    if (!cards || !cards.length) { if (focused) toNearest(s); return; }
    var box = element('section', 'tv-sr');
    box.appendChild(element('h2', 'tv-sr-h', heading));
    var track = element('div', 'tv-sr-track');
    box.appendChild(track);
    TV.focus.row(track, {
      onFocus: function (item, at) {
        var x = -Math.max(0, at - 2) * CARD_PX;
        track.style.webkitTransform = track.style.transform = 'translateX(' + x + 'px)';
        lift(s, box);
      },
    });
    for (var i = 0; i < cards.length && i < MOST; i++) track.appendChild(cardOf(cards[i]));
    // In a fixed order: what was asked of the AI, the library, then the rest.
    var after = null, order = ['ask', 'library', 'elsewhere'];
    for (var j = order.indexOf(id) + 1; j < order.length && !after; j++) after = s.rows[order[j]] ? s.rows[order[j]].box : null;
    s.right.insertBefore(box, after);
    s.rows[id] = { box: box, track: track };
    if (focused) TV.focus.to(track.querySelector('[data-f]'));
  }

  /* The results scroll up as the focus goes down them: a row that would not show whole comes to their top. */
  function lift(s, box) {
    var top = box.offsetTop || 0;
    var y = top + (box.offsetHeight || 0) > SEEN_PX ? Math.max(0, top - UNDER_BAR_PX) : 0;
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

  function say(s, text) {
    s.note.textContent = text || '';
    if (text) s.note.removeAttribute('hidden'); else s.note.setAttribute('hidden', '');
  }

  /* ── asking ── */

  function query(s) { return s.field.value.replace(/^\s+|\s+$/g, ''); }

  function changed(s) {
    var q = query(s);
    s.args.q = s.field.value;
    clearTimeout(s.rest);
    s.seq += 1;
    s.asked = null;
    row(s, 'ask', '', null);
    showAsk(s, q);
    if (!q) {
      row(s, 'library', '', null);
      row(s, 'elsewhere', '', null);
      say(s, 'Find films and shows, in your library and beyond.');
      return;
    }
    find(s, q, s.seq, true);
    if (q.length >= FAR_MIN) s.rest = setTimeout(TV.safe(function () { find(s, q, s.seq, false); }), REST_MS);
  }

  /* `near`: the library alone, as each key is typed. */
  function find(s, q, seq, near) {
    TV.api.get('app/search?q=' + encodeURIComponent(q) + (near ? '&only=library' : ''), function (status, got) {
      if (seq !== s.seq || now !== s) return;
      if (status !== 200) {
        say(s, status === 429 ? 'Too many searches. Wait a moment.' : 'Can’t search right now. Check the connection and try again.');
        return;
      }
      row(s, 'library', 'In your library', got.library);
      if (!near) row(s, 'elsewhere', 'Not in your library', got.elsewhere);
      var none = !(got.library && got.library.length) && !(got.elsewhere && got.elsewhere.length);
      say(s, none && (!near || q.length < FAR_MIN) ? 'Nothing found for “' + q + '”.' : '');
    });
  }

  /* The AI row: "Ask: <the words>", where this TV may ask. */
  function showAsk(s, q) {
    var on = Boolean(can && can.ai) && q.length >= FAR_MIN;
    if (on) {
      s.askWords.textContent = '“' + q + '”';
      s.ask.className = 'tv-ask';
      s.ask.removeAttribute('hidden');
    } else {
      s.ask.setAttribute('hidden', '');
    }
  }

  function askAi(s) {
    var q = query(s);
    if (!q || s.asked === q) return;
    var seq = s.seq;
    s.asked = q;
    s.ask.className = 'tv-ask is-busy';
    var tries = 0;
    var heard = TV.safe(function (status, got) {
      if (seq !== s.seq || now !== s) return;
      if ((status === 200 || status === 202) && got.status === 'running' && got.run_id && tries < ASK_TRIES) {
        tries += 1;
        setTimeout(TV.safe(function () {
          if (seq === s.seq && now === s) TV.api.get('app/ask/' + encodeURIComponent(got.run_id), heard);
        }), ASK_EVERY_MS);
        return;
      }
      s.ask.className = 'tv-ask';
      var cards = status === 200 ? (got.owned || []).concat(got.others || []) : [];
      if (!cards.length) {
        s.asked = null;
        TV.toast(status === 200 ? 'No ideas for that. Try other words.' : status === 429 ? 'Too many questions. Wait a moment.' : 'Ask isn’t available right now.');
        return;
      }
      row(s, 'ask', 'Ideas for “' + q + '”', cards);
      var first = s.rows.ask.track.querySelector('[data-f]');
      if (within(TV.focus.current(), s.askRow)) TV.focus.to(first);
    });
    TV.api.post('app/ask', { q: q }, heard);
  }

  /* ── typing on a phone ── */

  function phone(s, on) {
    s.phoneOn = on;
    s.phone.textContent = on ? 'Stop typing on your phone' : 'Type on your phone';
    if (on) s.phoneNote.removeAttribute('hidden'); else s.phoneNote.setAttribute('hidden', '');
  }

  function askPhone(s) {
    var on = !s.phoneOn;
    TV.api.post('search-ask', { on: on }, function (status) {
      if (now !== s) return;
      if (status === 200) phone(s, on);
      else TV.toast(status === 429 ? 'Too many tries. Wait a moment.' : 'Can’t reach mediaman. Try again.');
    });
  }

  /* What a phone typed, as tv.js's poll brings it. */
  function polled(answer) {
    var s = now;
    if (!s || !answer || answer.state !== 'ready') return;
    if (s.phoneOn && !answer.search_asked) { phone(s, false); return; }
    var text = answer.search_text;
    if (!s.phoneOn || typeof text !== 'string' || text === s.typed) return;
    s.typed = text;
    if (text === s.field.value) return;
    s.field.value = text;
    changed(s);
  }

  /* ── the screen ── */

  function type(s, what) {
    var value = s.field.value;
    if (what === 'delete') value = value.slice(0, -1);
    else if (what === 'clear') value = '';
    else value += what;
    s.field.value = value;
    changed(s);
  }

  function draw(el, args) {
    var s = { el: el, args: args, rows: {}, seq: 0, rest: null, asked: null, phoneOn: false, typed: null, lastLeft: null };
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
    left.appendChild(element('p', 'tv-s-hint', 'Hold the mic button on your remote and speak'));
    TV.keyboard(left, function (what) { type(s, what); });
    var alt = TV.focus.row(left.appendChild(element('div', 'tv-s-alt')));
    s.phone = alt.appendChild(element('button', 'tv-s-btn'));
    s.phone.setAttribute('type', 'button');
    s.phone.setAttribute('data-f', '');
    s.phone.onclick = TV.safe(function () { askPhone(s); });
    s.phoneNote = left.appendChild(element('p', 'tv-s-hint tv-s-phone', 'Open mediaman on a phone paired with this TV. What you type there shows here.'));
    phone(s, false);

    var side = page.appendChild(element('div', 'tv-s-right'));
    var right = s.right = side.appendChild(element('div', 'tv-s-results'));
    s.note = right.appendChild(element('p', 'tv-s-note'));
    s.askRow = TV.focus.row(right.appendChild(element('div', 'tv-ask-row')), { onFocus: function () { lift(s, s.askRow); } });
    var ask = s.ask = s.askRow.appendChild(element('button', 'tv-ask'));
    ask.setAttribute('type', 'button');
    ask.setAttribute('data-f', '');
    ask.appendChild(element('span', 'tv-ask-lead', 'Ask:'));
    s.askWords = ask.appendChild(element('span', 'tv-ask-q'));
    ask.onclick = TV.safe(function () { askAi(s); });

    field.value = args.q || '';
    changed(s);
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

  /* Enter in the field: TMDB at once, the field let go, and the focus on what was found. */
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
    if (onRight && what === 'up' && at === firstRight(s)) {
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

  TV.screen.add('search', {
    draw: draw,
    key: key,
    // Back first lets go of the field, as a TV's own keyboard would close.
    back: function () {
      if (!now || document.activeElement !== now.field) return false;
      now.field.blur();
      return true;
    },
    leave: function () {
      var s = now;
      now = null;
      if (!s) return;
      clearTimeout(s.rest);
      if (s.phoneOn) TV.api.post('search-ask', { on: false });
    },
  });

  if (window.MMTV && window.MMTV.onPoll) window.MMTV.onPoll(TV.safe(polled));
})();
