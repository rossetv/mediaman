/** Profile › What you like: the portrait mediaman made of the person's taste, drawn by the server
 *  (panes/_taste.html), kept up to date here. More and Less on each style, a line at the foot of
 *  the view to tell mediaman anything, and a strip that says what a rewrite of the portrait is
 *  doing. Opened from an answer, it lands at the styles. Requires: core/api.js (MM.api),
 *  core/dom.js (MM.dom). watch/ask.js (MMWatch.ask), where loaded, says whose page this is.
 *
 *   GET /api/account/taste/portrait    → {available, portrait: {made_at, lanes: [{key, share,
 *                                        was_share, new}], …} | null, updating, seen_made_at, note,
 *                                        left, …}, asked on load and while a rewrite runs
 *   GET /api/account/taste             → the portrait's HTML, put in place once a new one is made
 *   GET /api/account/taste/styles      → {styles: [{key, name, anchors, choice, source}]}
 *   PUT /api/account/taste/styles/KEY  {choice: -1|0|1} → {key, choice}
 *   GET /api/account/taste/chat        → {messages: [{role, text}], left, available}
 *   POST /api/account/taste/chat       {message} → {reply, note, choices, left, updating, held},
 *                                        or {status: limit|off}
 *   PUT /api/account/taste/note        {note} → {note, updating, held}: only while the chat
 *                                        cannot answer
 *
 *  For the check-in (profile-taste-checkin.js): each time the portrait's JSON is read or changes,
 *  document gets mm:taste-portrait with that JSON as its detail; the Check in button calls
 *  window.MMTasteCheckin.open(). Each change saved dispatches mm:taste-changed on document.
 */
(function () {
  'use strict';

  var pane = document.querySelector('[data-you-group="profile"]');
  if (!pane || !window.MM || !MM.api || !MM.dom) return;
  var view = pane.querySelector('[data-view="profile/taste"]');
  if (!view) return;

  var URL_ = '/api/account/taste';
  var POLL_MS = 4000;
  var QUICK_POLLS = 45; // three minutes; a rewrite takes one or two
  var SLOW_POLL_MS = 20000; // after that it is still followed, less often, and says so
  var SAID_MS = 2600;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  var dock = view.querySelector('#taste-dock');
  var live = view.querySelector('#taste-said');

  var portraitJson = null; // the last GET /portrait
  var styles = {}; // key → {key, name, anchors, source, choice, saved}
  var stylesIn = false;
  var stylesFailed = false;
  var chat = { loaded: false, available: true, left: null, busy: false, shut: null };
  var note = null;
  var noteChanged = function () {}; // the hand-written note's form, told of a note changed elsewhere
  var strip = null; // what the status strip says: {state, …}
  var moved = null; // lanes a rewrite moved, while the page shows it
  var polls = 0;
  var timer = null;
  var FILL_MS = 60000; // a lookup's twenty seconds, and a slow TMDB's last answer after them
  var fillSince = 0;
  var fillTimer = null;

  function root() { return view.querySelector('#taste-portrait'); }
  function all(sel, from) { return Array.prototype.slice.call((from || view).querySelectorAll(sel)); }
  function say(text) {
    if (!live) return;
    live.textContent = '';
    setTimeout(function () { live.textContent = text; }, 30);
  }
  var telling = false; // this page's own mm:taste-changed, on its way
  function changed() {
    telling = true;
    try { document.dispatchEvent(new CustomEvent('mm:taste-changed')); } finally { telling = false; }
  }
  function publish() {
    if (portraitJson) document.dispatchEvent(new CustomEvent('mm:taste-portrait', { detail: portraitJson }));
  }
  function scrollTo(node, block) {
    if (node) node.scrollIntoView({ behavior: calm.matches ? 'auto' : 'smooth', block: block || 'center' });
  }

  /* Whose page this is goes with each write, as search knows it, so a page left open of someone
     else's is refused. Without search's module, or when it cannot say, the write goes without and
     is served; a refusal then reloads the page, to show whose it is now. */
  function write(method, path, body) {
    var ask = window.MMWatch && window.MMWatch.ask;
    var known = !ask || ask.state() ? Promise.resolve() : ask.load().catch(function () {});
    return known.then(function () {
      var who = ask && ask.state() && ask.state().account;
      return MM.api[method](URL_ + path, body, who ? { headers: { 'X-Assist-Account': who } } : {});
    }).catch(function (err) {
      if (err && err.error === 'other_account') {
        if (ask) ask.load(); else window.location.reload();
      }
      throw err;
    });
  }

  /* ── The strip under the banner: what a rewrite is doing, or why none started ── */

  function when(iso) {
    var at = new Date(iso);
    if (!iso || isNaN(at)) return '';
    var clock = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    var days = Math.round((new Date(at).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'at ' + clock;
    if (days === 1) return 'tomorrow at ' + clock;
    return 'on ' + MM.dom.day(at) + ' at ' + clock;
  }

  /* Why a rewrite asked for was not started, and when the next may be. */
  function heldWords(held) {
    var next = held && when(held.next_at);
    var reason = held && held.reason;
    if (reason === 'wait') return 'mediaman rewrites a portrait at most once an hour' + (next ? ', so the next can start ' + next : '') + '.';
    if (reason === 'daily') return 'You’ve had today’s rewrites' + (next ? '. The next can run ' + next : '; the next can run tomorrow') + '.';
    if (reason === 'site_daily') return 'mediaman has written all the portraits it may today' + (next ? '. Yours can follow ' + next : '; yours can follow tomorrow') + '.';
    if (reason === 'busy') return 'A rewrite is already under way. What you said goes into the next.';
    if (reason === 'off') return 'The AI is off for now, so the portrait can’t be rewritten' + (next ? ' until ' + next.replace(/^at /, '') : '') + '.';
    return 'The portrait itself catches up at the next update.';
  }

  function words() {
    var p = portraitJson && portraitJson.portrait;
    if (!strip) return null;
    if (strip.state === 'updating') {
      var slow = polls > QUICK_POLLS;
      // A library scan's rewrite is said plainly: the person may have said nothing.
      var scan = portraitJson && portraitJson.updating_by === 'scan';
      return {
        title: !p ? 'Writing your portrait' : scan ? 'Updating your portrait…' : 'Rewriting your portrait from what you said',
        sub: slow ? 'This is taking longer than usual. It shows here as soon as it is ready.'
          : 'This takes about a minute. ' + (p ? 'What you see stays until the new one is ready.' : 'You can leave; it will be here when you come back.')
      };
    }
    if (strip.state === 'landed') {
      if (strip.first) return { title: 'Your portrait is ready', sub: 'Written from what you watch and what you told mediaman.' };
      return { title: p && p.made_by === 'scan' ? 'Updated' : 'Updated from what you wrote', sub: moved && moved.length ? '' : 'The wording changed; your styles kept their places.' };
    }
    if (strip.state === 'stalled') return { title: 'Couldn’t update this time', sub: (strip.scan ? '' : 'Your words are saved. ') + 'mediaman tries again after the next library scan.' };
    if (strip.state === 'held') return { title: 'Your portrait updates later', sub: heldWords(strip.held) + ' What you said counts in your picks and searches already.' };
    return { title: 'Saved. Your words count in your picks and searches from now.', sub: heldWords(strip.held) };
  }

  function movedChip(c) {
    var down = c.kind === 'down';
    return el('button', 'tp-got tp-got--' + (down ? 'less' : 'more'), [
      icon(down ? 'i-arrow-down' : 'i-arrow-up'),
      el('b', null, c.kind === 'new' ? 'New' : c.from + '% to ' + c.to + '%'),
      el('span', null, c.name)
    ], { type: 'button', 'data-show-style': c.key });
  }

  /* Where the focus was left for the strip that says what landed: the Tell button, or the page when
     the strip that held it was drawn again. Forgotten once the person puts it anywhere else. */
  var focusLeftAt = null;
  document.addEventListener('focusin', function (e) {
    if (focusLeftAt && e.target !== focusLeftAt) focusLeftAt = null;
  });

  function drawStrip() {
    var slot = view.querySelector('#tp-status-slot');
    if (!slot) return;
    var w = words();
    // With no portrait the banner says what is being written; the strip speaks only for the rest.
    if (!w || (strip.state === 'updating' && !(portraitJson && portraitJson.portrait) && root().classList.contains('is-bare'))) {
      slot.replaceChildren();
      focusLeftAt = null;
      return;
    }
    var old = slot.querySelector('.tp-status');
    if (old && old.getAttribute('data-state') === strip.state && old.getAttribute('data-said') === w.title + w.sub) return;
    var kids = [el('b', null, w.title), el('span', null, w.sub)];
    if (strip.state === 'landed' && moved && moved.length) kids.push(el('div', 'tp-status__moved', moved.map(movedChip)));
    var box = el('div', 'tp-status' + (strip.state === 'updating' ? ' is-working' : ''), [
      el('span', 'ask__orb', icon(strip.state === 'landed' ? 'i-check' : strip.state === 'updating' ? 'i-sparkles' : 'i-circle-info')),
      el('div', 'tp-status__words', kids),
      strip.state !== 'updating' && el('button', 'tp-status__x', icon('i-xmark'), { type: 'button', 'aria-label': 'Dismiss', 'data-status-x': '' })
    ], { id: 'tp-status', 'data-state': strip.state, 'data-said': w.title + w.sub, role: 'status' });
    // The same state said again keeps its node, so the focus and a screen reader are left alone.
    if (old && old.getAttribute('data-state') === strip.state) {
      old.replaceChildren.apply(old, Array.prototype.slice.call(box.childNodes));
      old.setAttribute('data-said', w.title + w.sub);
    } else {
      var held = old && old.contains(document.activeElement);
      slot.replaceChildren(box);
      if (held) focusLeftAt = document.body;
    }
    // The strip that says what landed takes the focus a portrait swap or its own redraw left without a home.
    var shownStrip = slot.querySelector('.tp-status');
    if (focusLeftAt && shownStrip && strip.state === 'landed') {
      var left = focusLeftAt;
      var at = document.activeElement;
      focusLeftAt = null;
      if (!at || at === document.body || at === left) {
        shownStrip.tabIndex = -1;
        shownStrip.focus({ preventScroll: true });
      }
    }
  }

  function setStrip(next) {
    var had = strip && strip.state;
    strip = next;
    if (had === 'landed' && (!next || next.state !== 'landed')) moved = null;
    drawWas();
    drawStrip();
  }

  /* Whole on the screen, clear of the line to tell mediaman. */
  function inSight(node) {
    if (!node) return false;
    var r = node.getBoundingClientRect();
    var v = view.getBoundingClientRect();
    var bottom = Math.min(v.bottom, window.innerHeight);
    if (form && dock && !dock.hidden) bottom = Math.min(bottom, form.getBoundingClientRect().top);
    return r.height > 0 && r.top >= Math.max(v.top, 0) && r.bottom <= bottom;
  }

  /* ── The lanes a rewrite moved: "from 20%" on each, while it is new to the person ── */

  function movedOf(p) {
    if (!p || !Array.isArray(p.lanes)) return [];
    return p.lanes.filter(function (l) { return l && l.key && (l.new || (typeof l.was_share === 'number' && l.share && l.was_share !== l.share)); })
      .map(function (l) {
        return { key: l.key, name: l.name, from: l.was_share, to: l.share, kind: l.new ? 'new' : l.share > l.was_share ? 'up' : 'down' };
      });
  }

  function drawWas() {
    var by = {};
    (moved || []).forEach(function (c) { by[c.key] = c; });
    all('.tp-lane[data-style]').forEach(function (lane) {
      var tag = lane.querySelector('.tp-lane__was');
      var c = by[lane.getAttribute('data-style')];
      if (!tag) return;
      tag.hidden = !c;
      tag.replaceChildren();
      if (c) tag.append(icon(c.kind === 'down' ? 'i-arrow-down' : 'i-arrow-up'), c.kind === 'new' ? 'New' : 'from ' + c.from + '%');
    });
  }

  /* ── The portrait as JSON: read on load and while a rewrite runs ── */

  function take(data) {
    var before = portraitJson;
    portraitJson = data;
    var p = data && data.portrait;
    var made = (p && p.made_at) || '';
    var shown = root() ? root().getAttribute('data-made') || '' : '';
    if (typeof data.note === 'string' && data.note !== note) {
      note = data.note;
      showNote();
      noteChanged(note);
    }
    if (data.available === false) quiet();
    // The chat's own count, once it is in, is the one the line keeps to.
    if (typeof data.left === 'number' && !chat.loaded) { chat.left = data.left; syncTell(); }
    var fresh = made !== shown;
    if (!fresh) seed(p);
    // A portrait new to the person shows what moved since the one before, until they say they have seen it.
    if (!before && p && made !== data.seen_made_at) moved = movedOf(p);
    var wasUpdating = strip && strip.state === 'updating';
    if (fresh) {
      moved = shown ? movedOf(p) : null;
      return swapIn().then(loadStyles).then(function () {
        if (wasUpdating || before) {
          // Landed while the person is here: the strip says so, with nothing over it, unless they
          // are still writing on the line.
          setStrip({ state: 'landed', first: !shown });
          var atLine = writing();
          if (!atLine) closeDock();
          // One they asked for is seen as it lands; a scan's waits for the check-in on their next visit.
          if (p && p.made_by === 'person' && made !== data.seen_made_at) {
            data.seen_made_at = made;
            write('put', '/seen', { made_at: made }).catch(function () {});
          }
          var told = !shown ? 'Your portrait is ready.'
            : p && p.made_by === 'scan' ? 'Your portrait was updated.' : 'Your portrait was updated from what you wrote.';
          // Someone at the line is told on it, never by a toast laid over it.
          if (atLine) landedLine(shown ? 'Portrait updated.' : 'Your portrait is ready.');
          else if (window.UIFeedback && !inSight(view.querySelector('#tp-status'))) {
            UIFeedback.toast(told, { variant: 'success', action: { label: 'See', onClick: seeStatus } });
          }
          say(told);
        } else {
          setStrip(null);
        }
        if (data.updating) follow();
        publish();
      });
    }
    if (data.updating) {
      if (!wasUpdating) setStrip({ state: 'updating' });
      else drawStrip();
      if (!timer) follow();
    } else if (wasUpdating) {
      setStrip({ state: 'stalled', scan: !!before && before.updating_by === 'scan' });
      say('Your portrait couldn’t be updated this time.');
    } else if (!before && !strip && data.held) {
      // A rewrite asked for on an earlier visit and put off: why, and when the next can run.
      setStrip({ state: 'held', held: data.held });
    } else {
      drawWas();
    }
    if (!data.updating) stopFollowing();
    wear(p);
    followFill(data);
    publish();
    return Promise.resolve();
  }

  /* Posters looked up behind the page, put on the tiles that showed only a title, and on the wall
     behind the summary. A tile keeps its size and the wall lies behind the words, so nothing moves
     as they arrive. */
  function wear(p) {
    var r = root();
    if (!p || !r) return;
    wall(r, p);
    [p.lanes, p.offers].forEach(function (list) {
      (Array.isArray(list) ? list : []).forEach(function (st) {
        (st && Array.isArray(st.anchors) ? st.anchors : []).forEach(function (a) {
          if (!a || !own(a.poster)) return;
          all('.tp-pp', r).forEach(function (tile) {
            if (tile.getAttribute('title') !== a.title || tile.querySelector('img')) return;
            tile.prepend(el('img', null, null, {
              src: a.poster, srcset: a.poster + ' 185w, ' + a.poster.replace('/w185/', '/w342/') + ' 342w',
              sizes: '112px', alt: '', loading: 'lazy', decoding: 'async', 'data-broken-on-error': ''
            }));
          });
        });
      });
    });
  }

  /* The wall as the server draws it: the first three posters of each lane, twelve times round. */
  function wall(r, p) {
    var arts = r.querySelector('.tp-hero:not(.is-bare) > .tp-hero__arts');
    if (!arts) return;
    var srcs = [];
    (Array.isArray(p.lanes) ? p.lanes : []).forEach(function (lane) {
      (lane && Array.isArray(lane.anchors) ? lane.anchors.slice(0, 3) : []).forEach(function (a) {
        if (a && own(a.poster)) srcs.push(a.poster.replace('/w185/', '/w342/'));
      });
    });
    if (!srcs.length) return;
    var want = [];
    for (var i = 0; i < 12; i += 1) want.push(srcs[i % srcs.length]);
    var box = arts.querySelector('.tp-hero__wall');
    var has = box ? all('img', box).map(function (img) { return img.getAttribute('src'); }) : [];
    if (has.join(' ') === want.join(' ')) return;
    var fresh = el('div', 'tp-hero__wall', want.map(function (src) {
      return el('img', null, null, { src: src, alt: '', decoding: 'async', 'data-broken-on-error': '' });
    }));
    if (box) box.replaceWith(fresh); else arts.prepend(fresh);
  }

  /* While the server looks the posters up, read again now and then, for as long as a lookup can
     take. Once done, the styles too, for what was told. */
  function followFill(data) {
    clearTimeout(fillTimer);
    fillTimer = null;
    if (!data.filling) {
      if (fillSince) { fillSince = 0; loadStyles(); }
      return;
    }
    if (!fillSince) fillSince = Date.now();
    if (Date.now() - fillSince >= FILL_MS) return;
    fillTimer = setTimeout(function () { if (!timer) read().catch(function () {}); }, POLL_MS);
  }

  /* The portrait's own styles, where each stands, as the JSON has them: known before the list of
     styles is in, so a press is sent from where it really stands. */
  function seed(p) {
    if (!p) return;
    [['lane', p.lanes], ['offer', p.offers]].forEach(function (group) {
      (Array.isArray(group[1]) ? group[1] : []).forEach(function (st) {
        if (!st || typeof st.key !== 'string' || !st.key || styles[st.key]) return;
        var choice = st.choice > 0 ? 1 : st.choice < 0 ? -1 : 0;
        styles[st.key] = { key: st.key, name: st.name, anchors: st.anchors || [], source: group[0], choice: choice, saved: choice };
      });
    });
  }

  function read() {
    return MM.api.get(URL_ + '/portrait').then(take);
  }

  /* While a rewrite runs: every few seconds for three minutes, then now and then, never giving up
     on it unseen: the strip says it is taking longer. */
  function follow() {
    clearTimeout(timer);
    if (!strip || strip.state !== 'updating') setStrip({ state: 'updating' });
    timer = setTimeout(function () {
      polls += 1;
      if (polls === QUICK_POLLS + 1) drawStrip();
      read().then(function () {
        if (portraitJson && portraitJson.updating) follow();
      }, function () { follow(); });
    }, polls >= QUICK_POLLS ? SLOW_POLL_MS : POLL_MS);
  }

  function stopFollowing() {
    clearTimeout(timer);
    timer = null;
    polls = 0;
  }

  var FOCUSABLE = 'button, a[href], input, select, textarea, [tabindex]';

  /* A new portrait put in place whole, drawn as it will stay: its styles' choices and what moved
     set before it is shown, the person's own words kept as they stand, the focus and the place
     on the page kept. */
  function swapIn() {
    return fetch(URL_, { credentials: 'same-origin', headers: { Accept: 'text/html' } }).then(function (resp) {
      if (!resp.ok) throw new Error('not loaded');
      return resp.text();
    }).then(function (html) {
      var got = new DOMParser().parseFromString(html, 'text/html').querySelector('#taste-portrait');
      var old = root();
      if (!got || !old) return;
      var fresh = document.importNode(got, true);
      var focus = document.activeElement && old.contains(document.activeElement) ? document.activeElement : null;
      var nth = focus ? all(FOCUSABLE, old).indexOf(focus) : -1;
      var hold = focus && (focus.getAttribute('data-steer') ? '[data-steer="' + focus.getAttribute('data-steer') + '"][data-want="' + focus.getAttribute('data-want') + '"]'
        : focus.id ? '#' + focus.id
        : focus.getAttribute('data-mix') ? 'button[data-mix="' + CSS.escape(focus.getAttribute('data-mix')) + '"]' : null);
      var words = old.querySelector('.tp-words');
      var newWords = fresh.querySelector('.tp-words');
      if (words && newWords) newWords.replaceWith(words);
      dress(fresh);
      var top = view.scrollTop;
      old.replaceWith(fresh);
      view.scrollTop = top;
      drawWas();
      drawStrip();
      if (focus) {
        // A control the new portrait lacks leaves the focus on the strip (or, with no strip, the Tell
        // button), never on whatever sits in its place and never on the page.
        var back = hold ? fresh.querySelector(hold) : all(FOCUSABLE, fresh)[nth];
        if (!back) {
          back = view.querySelector('#tp-status');
          if (back) back.tabIndex = -1;
          else { back = view.querySelector('[data-tell]'); focusLeftAt = back; }
        }
        (back || fresh).focus({ preventScroll: true });
      }
    });
  }

  /* What the server's HTML cannot know: where each style stands, the styles chosen that this
     portrait lacks, whether More and Less may be offered, and whether mediaman can talk. */
  function dress(node) {
    node.classList.toggle('is-unsteered', stylesFailed);
    node.classList.toggle('is-quiet', !chat.available);
    all('.tp-lane', node).forEach(function (lane) {
      var key = lane.getAttribute('data-style');
      var fixed = lane.querySelector('.tp-lane__fixed');
      var steerable = !!key && (!stylesIn || !!styles[key]);
      var group = lane.querySelector('.tp-steer');
      if (group) group.hidden = !steerable;
      if (fixed) fixed.hidden = steerable;
    });
    syncSteer(node);
    drawTold(node);
    var check = node.querySelector('[data-checkin]');
    if (check) check.hidden = !window.MMTasteCheckin;
    var label = node.querySelectorAll('[data-tell-label]');
    Array.prototype.forEach.call(label, function (n) {
      var bare = node.classList.contains('is-bare');
      n.textContent = chat.available ? (bare ? 'Tell it what you like' : 'Tell mediaman') : 'Write a note';
      var ico = n.previousElementSibling;
      if (ico && ico.tagName.toLowerCase() === 'svg') MM.dom.setIcon(ico, chat.available ? 'i-sparkles' : 'i-pencil');
    });
  }

  /* ── More and Less ── */

  function settled(s) {
    if (!s) return '';
    if (s.source === 'offer') return s.choice > 0 ? 'You’d try this.' : s.choice < 0 ? 'Not for you.' : '';
    return s.choice > 0 ? 'You asked for more of this.' : s.choice < 0 ? 'You asked for less of this.' : '';
  }

  function syncSteer(node) {
    all('[data-steer]', node).forEach(function (b) {
      var s = styles[b.getAttribute('data-steer')];
      if (s) b.setAttribute('aria-pressed', String(s.choice === Number(b.getAttribute('data-want'))));
    });
    all('[data-style]', node).forEach(function (n) {
      var s = styles[n.getAttribute('data-style')];
      if (s) n.setAttribute('data-choice', String(s.choice));
    });
    all('[data-said]', node).forEach(function (n) {
      var s = styles[n.getAttribute('data-said')];
      if (s && !n.classList.contains('is-new')) n.textContent = settled(s);
    });
  }

  function steerGroup(s) {
    return el('div', 'tp-steer', [
      el('button', 'tp-steer__b', [icon('i-plus'), 'More'], { type: 'button', 'data-steer': s.key, 'data-want': '1', 'aria-pressed': 'false' }),
      el('button', 'tp-steer__b', [icon('i-minus'), 'Less'], { type: 'button', 'data-steer': s.key, 'data-want': '-1', 'aria-pressed': 'false' })
    ], { role: 'group', 'aria-label': s.name });
  }

  function own(url) { return typeof url === 'string' && /^\/(?![/\\])/.test(url); }

  function tint(title) {
    var t = window.MMWatch && MMWatch.core && MMWatch.core.tint;
    return t ? t(title) : '0';
  }

  function drawTold(node) {
    var box = (node || view).querySelector('#tp-told');
    var list = box && box.querySelector('#tp-told-list');
    if (!list) return;
    var told = Object.keys(styles).map(function (k) { return styles[k]; }).filter(function (s) { return s.source === 'chosen'; });
    list.replaceChildren.apply(list, told.map(function (s) {
      var first = (s.anchors || [])[0];
      var titles = (s.anchors || []).map(function (a) { return a && a.title; }).filter(Boolean).join(', ');
      return el('li', 'tp-toldi', [
        first && el('span', 'tp-pp', own(first.poster) && el('img', null, null, { src: first.poster, alt: '', loading: 'lazy', decoding: 'async', 'data-broken-on-error': '' }),
          { 'data-tint': tint(first.title), 'data-noart': '', 'aria-hidden': 'true' }),
        el('span', 'tp-toldi__name', [s.name, el('small', null, titles || 'You told mediaman')]),
        steerGroup(s)
      ], { 'data-style': s.key });
    }));
    box.hidden = !told.length;
    syncSteer(box);
  }

  function takeStyles(list) {
    var was = styles;
    styles = {};
    (Array.isArray(list) ? list : []).forEach(function (s) {
      if (!s || typeof s.key !== 'string' || !s.key || typeof s.name !== 'string' || styles[s.key]) return;
      s.choice = s.saved = s.choice > 0 ? 1 : s.choice < 0 ? -1 : 0;
      // A press still on its way stands as pressed, not as the list read before it.
      if (sending[s.key] && was[s.key]) { s.choice = was[s.key].choice; s.saved = was[s.key].saved; }
      styles[s.key] = s;
    });
    stylesIn = true;
  }

  function notice(on) {
    var r = root();
    var had = view.querySelector('.tp-notice');
    if (!on) { if (had) had.remove(); return; }
    if (had || !r) return;
    var retry = el('button', 'watch-notice__retry', 'Try again', { type: 'button', 'data-retry': '' });
    var box = el('p', 'watch-notice tp-notice', [el('span', null, 'Couldn’t load where your styles stand, so More and Less are missing for now.'), retry], { role: 'status' });
    var slot = r.querySelector('#tp-status-slot');
    if (slot) slot.after(box);
  }

  function loadStyles() {
    return MM.api.get(URL_ + '/styles').then(function (data) {
      takeStyles(data && data.styles);
      stylesFailed = false;
      notice(false);
    }, function () {
      stylesFailed = true;
      notice(true);
    }).then(function () {
      if (root()) dress(root());
    });
  }

  var saidTimers = {};
  function said(key, kids, fresh) {
    all('[data-said="' + key + '"]').forEach(function (n) {
      n.replaceChildren.apply(n, [].concat(kids).filter(Boolean).map(function (k) { return typeof k === 'string' ? document.createTextNode(k) : k.cloneNode(true); }));
      n.classList.toggle('is-new', !!fresh);
    });
    clearTimeout(saidTimers[key]);
    if (fresh) {
      saidTimers[key] = setTimeout(function () {
        all('[data-said="' + key + '"]').forEach(function (n) { n.classList.remove('is-new'); });
        said(key, settled(styles[key]));
      }, SAID_MS);
    }
  }

  /* One save at a time for a style: a press while one is on its way is sent once it is back. */
  var sending = {};
  function send(key) {
    var s = styles[key];
    if (!s || sending[key]) return;
    var want = s.choice;
    sending[key] = true;
    write('put', '/styles/' + encodeURIComponent(key), { choice: want }).then(function () {
      sending[key] = false;
      s.saved = want;
      if (s.choice !== want) { send(key); return; }
      said(key, [icon('i-check'), want ? 'Saved. Counts from your next picks.' : 'Saved. No preference now.'], true);
      say(want > 0 ? 'More of ' + s.name + '. Saved.' : want < 0 ? 'Less of ' + s.name + '. Saved.' : 'No preference for ' + s.name + '. Saved.');
      changed();
    }, function (err) {
      sending[key] = false;
      s.choice = s.saved;
      syncSteer();
      said(key, 'Not saved.', true);
      say('Not saved. ' + s.name + ' is as it was.');
      if (window.UIFeedback) UIFeedback.toast(MM.api.messageOf(err, 'Couldn’t save that, so nothing changed. Try again in a moment.'), { variant: 'error' });
    });
  }

  function press(button) {
    var key = button.getAttribute('data-steer');
    var s = styles[key];
    if (!s && !stylesIn) {
      // Pressed before anything is in: it stands where the server drew it.
      var host = button.closest('[data-style]');
      var name = host && host.querySelector('.tp-lane__name, .tp-offer__name');
      var at = Number((host && host.getAttribute('data-choice')) || 0);
      s = styles[key] = { key: key, name: name ? name.textContent : key, anchors: [], source: host && host.classList.contains('tp-offer') ? 'offer' : 'lane', choice: at, saved: at };
    }
    if (!s) return;
    var want = Number(button.getAttribute('data-want'));
    s.choice = s.choice === want ? 0 : want;
    syncSteer();
    said(key, '');
    send(key);
  }

  /* After the chat changed some: as the list now stands, and any new style put in with them. */
  function apply(choices) {
    if (!Array.isArray(choices) || !choices.length) return;
    choices.forEach(function (c) {
      if (!c || typeof c.key !== 'string' || !c.key) return;
      var choice = c.choice > 0 ? 1 : c.choice < 0 ? -1 : 0;
      var s = styles[c.key];
      if (!s) {
        if (!choice || typeof c.name !== 'string') return;
        s = styles[c.key] = { key: c.key, name: c.name, anchors: [], source: 'chosen' };
      }
      s.choice = s.saved = choice;
    });
    if (root()) dress(root());
  }

  function flash(key) {
    var n = view.querySelector('[data-style="' + key + '"]');
    if (!n) return;
    scrollTo(n, 'center');
    n.classList.remove('is-flash');
    void n.offsetWidth;
    n.classList.add('is-flash');
    setTimeout(function () { n.classList.remove('is-flash'); }, 1300);
  }

  /* ── The line to tell mediaman on ── */

  var form = dock && dock.querySelector('#taste-tell');
  var box = dock && dock.querySelector('#taste-tell-in');
  var go = dock && dock.querySelector('#taste-tell-go');
  var line = dock && dock.querySelector('#taste-tell-line');
  var log = dock && dock.querySelector('#taste-said-log');
  var problem = null; // a line of its own for the last send that failed, until the box is typed in

  /* Why a message was not taken now, though it may be in a moment: the words stay to send again. */
  var HELD = {
    running: 'Your search is still being answered. Send this once it’s done.',
    chatting: 'mediaman is still answering another message. Try again in a moment.',
    busy: 'AI is busy just now. Try again in a moment.',
    stopping: 'AI is busy just now. Try again in a moment.'
  };

  function grow() {
    box.style.height = 'auto';
    box.style.height = Math.min(box.scrollHeight, 5 * 22 + 4) + 'px';
  }

  function syncTell() {
    if (!form) return;
    var n = box.value.length;
    var limit = chat.shut === 'limit' || chat.left === 0;
    var text;
    var tone = '';
    if (chat.busy) text = 'Answering. This takes a few seconds.';
    else if (problem) { text = problem; tone = 'bad'; }
    else if (limit) { text = 'No AI answers left today. What you typed is kept, More and Less still count, and you can send this tomorrow.'; tone = 'wait'; }
    else if (typeof chat.left === 'number') text = chat.left + (chat.left === 1 ? ' answer' : ' answers') + ' left today, shared with AI search' + (n > 400 ? ' · ' + n + ' of 500' : '');
    else text = '';
    line.textContent = text;
    line.setAttribute('data-tone', tone);
    form.classList.toggle('is-busy', chat.busy);
    form.classList.toggle('is-limit', limit);
    go.setAttribute('aria-disabled', String(chat.busy || limit || !box.value.trim()));
  }

  function setBox(text) {
    box.value = text;
    grow();
    syncTell();
  }

  function exchange(you, mm, receipt) {
    var kids = [];
    if (you) kids.push(el('p', 'tp-said__you', [el('span', 'sr-only', 'You said: '), you]));
    if (mm) {
      kids.push(el('p', 'tp-said__mm', [icon('i-sparkles'), el('span', null, [el('span', 'sr-only', 'mediaman: '), mm])]));
      var chips = [];
      if (receipt) {
        (receipt.choices || []).forEach(function (c) {
          if (!c || typeof c.key !== 'string' || typeof c.name !== 'string') return;
          var choice = c.choice > 0 ? 1 : c.choice < 0 ? -1 : 0;
          chips.push(el('button', 'tp-got tp-got--' + (choice > 0 ? 'more' : choice < 0 ? 'less' : 'none'), [
            icon(choice > 0 ? 'i-plus' : choice < 0 ? 'i-minus' : 'i-check'),
            el('b', null, choice > 0 ? 'More' : choice < 0 ? 'Less' : 'Cleared'),
            el('span', null, c.name)
          ], { type: 'button', 'data-show-style': c.key }));
        });
        if (receipt.noted) chips.push(el('span', 'tp-got tp-got--note', [icon('i-pencil'), el('span', null, 'Kept in your words')]));
      }
      if (chips.length) kids.push(el('p', 'tp-said__got', [el('span', 'sr-only', 'This changed: ')].concat(chips)));
    }
    return el('li', 'tp-said__x', kids);
  }

  function answering() {
    return el('p', 'tp-said__mm is-answering', [icon('i-sparkles'), el('span', null, [
      'mediaman is reading that',
      el('i', 'tp-said__dots', [el('i'), el('i'), el('i')], { 'aria-hidden': 'true' })
    ])], { role: 'status' });
  }

  function landedLine(text) {
    var hello = log.querySelector('.tp-said__none');
    if (hello) hello.remove();
    log.appendChild(el('li', 'tp-said__x', el('p', 'tp-said__mm tp-said__upd', [icon('i-check'), el('span', null, [
      text + ' ', el('button', 'txt', 'See it', { type: 'button', 'data-see-status': '' })
    ])])));
    down();
  }

  function seeStatus() {
    var folding = dock && dock.classList.contains('is-open') && !calm.matches;
    closeDock();
    var status = view.querySelector('#tp-status');
    if (!folding) { scrollTo(status, 'start'); return; }
    // Safari drops a smooth scroll begun while the line is still folding shut.
    setTimeout(function () { scrollTo(status, 'start'); }, 400);
  }

  /* How far up the screen the line reaches, so a toast stands above it rather than over it. */
  function lineReach() {
    var top = dock && !dock.hidden ? dock.getBoundingClientRect().top : window.innerHeight;
    document.documentElement.style.setProperty('--tp-line', Math.max(0, Math.round(window.innerHeight - top)) + 'px');
  }

  function none() {
    return el('li', 'tp-said__none', 'Say it as you would to a friend: what you are in the mood for, what you have gone off, what it got wrong. Each message uses one of your AI answers for the day.');
  }

  function down() {
    var scroll = dock.querySelector('.tp-dock__scroll');
    scroll.scrollTop = scroll.scrollHeight;
  }

  function openDock(text) {
    if (!dock || dock.hidden) {
      var noteBox = view.querySelector('#taste-note');
      var words = view.querySelector('#tp-words');
      if (words) scrollTo(words, 'center');
      if (noteBox && !view.querySelector('#taste-note-form').hidden) noteBox.focus({ preventScroll: true });
      return;
    }
    dock.classList.add('is-open');
    if (typeof text === 'string') setBox(text);
    down();
    if (document.activeElement !== box) box.focus({ preventScroll: true });
    if (typeof text === 'string') box.setSelectionRange(box.value.length, box.value.length);
  }

  /* Shut, the keyboard goes to the button that opens it again (or to opts.to), never to the box,
     whose focus would open it at once. opts.mine: shut by its own button, which Safari leaves
     unfocused when pressed. */
  function closeDock(opts) {
    if (!dock || !dock.classList.contains('is-open')) return;
    opts = opts || {};
    var at = document.activeElement;
    dock.classList.remove('is-open');
    if (!opts.mine && (!at || !dock.contains(at))) return;
    var to = opts.to || view.querySelector('.tp-hero [data-tell]') || view.querySelector('#tp-words [data-tell]');
    if (to) to.focus({ preventScroll: true });
    else if (at && dock.contains(at)) at.blur();
  }

  /* The line open with someone at it: its box in use, or words in it not yet sent. */
  function writing() {
    return !!dock && dock.classList.contains('is-open') && (document.activeElement === box || !!box.value.trim());
  }

  /* The AI cannot talk: the line goes, the note can be written by hand instead. */
  function quiet() {
    chat.available = false;
    if (dock) { dock.classList.remove('is-open'); dock.hidden = true; }
    var off = view.querySelector('#tp-words-off');
    if (off) off.hidden = false;
    handwrite();
    if (root()) dress(root());
  }

  /* The note's own form, in place of what mediaman keeps of it. */
  function handwrite() {
    var noteForm = view.querySelector('#taste-note-form');
    var words = view.querySelector('#tp-words');
    if (!noteForm || !words) return;
    noteForm.hidden = false;
    words.classList.add('is-written');
  }

  function loadChat() {
    if (!dock) return Promise.resolve();
    return MM.api.get(URL_ + '/chat').then(function (data) {
      chat.loaded = true;
      if (data && data.available === false) { quiet(); return; }
      var messages = (data && Array.isArray(data.messages)) ? data.messages : [];
      var rows = [];
      for (var i = 0; i < messages.length; i++) {
        var m = messages[i];
        if (!m || typeof m.text !== 'string' || !m.text) continue;
        if (m.role === 'person') {
          var next = messages[i + 1];
          var reply = next && next.role === 'mediaman' && typeof next.text === 'string' ? next.text : null;
          if (reply) i += 1;
          rows.push(exchange(m.text, reply));
        } else if (m.role === 'mediaman') {
          rows.push(exchange(null, m.text));
        }
      }
      log.replaceChildren.apply(log, rows.length ? rows : [none()]);
      if (typeof (data && data.left) === 'number') chat.left = data.left;
      dock.hidden = false;
      syncTell();
    }, function () {
      // No chat to have: the note's own form takes its place.
      chat.loaded = true;
      if (dock) dock.hidden = true;
      handwrite();
    });
  }

  function talk() {
    var text = box.value.replace(/\s+/g, ' ').trim();
    if (!text || chat.busy || chat.shut === 'limit' || chat.left === 0) return;
    chat.busy = true;
    problem = null;
    var row = exchange(text, null);
    var wait = answering();
    row.appendChild(wait);
    var hello = log.querySelector('.tp-said__none');
    if (hello) hello.remove();
    log.appendChild(row);
    box.value = '';
    grow();
    syncTell();
    down();
    say('Sent. mediaman is answering.');

    function undo(why, message) {
      row.remove();
      if (!log.children.length) log.appendChild(none());
      // A value set from code skips maxlength; the server refuses more.
      box.value = (box.value ? text + '\n' + box.value : text).slice(0, box.maxLength > 0 ? box.maxLength : 500);
      grow();
      chat.busy = false;
      if (why === 'limit') { chat.shut = 'limit'; chat.left = 0; }
      problem = message || null;
      syncTell();
      if (why === 'off') quiet();
    }

    write('post', '/chat', { message: text }).then(function (data) {
      if (data && (data.status === 'limit' || data.status === 'off')) { undo(data.status); return; }
      chat.busy = false;
      var noted = data && typeof data.note === 'string' && data.note !== note;
      var choices = data && Array.isArray(data.choices) ? data.choices : [];
      row.replaceWith(exchange(text, data && typeof data.reply === 'string' && data.reply ? data.reply : '…', { choices: choices, noted: noted }));
      down();
      if (noted) { note = data.note; showNote(); }
      apply(choices);
      if (data && typeof data.left === 'number') chat.left = data.left;
      if (chat.left === 0) chat.shut = 'limit';
      syncTell();
      if (data && data.reply) say('mediaman: ' + data.reply);
      if (noted || choices.length) changed();
      if (noted) rewriting(data);
      if (document.activeElement !== box && dock.contains(document.activeElement)) box.focus({ preventScroll: true });
    }, function (err) {
      var why = err && err.data && err.data.status;
      if (why === 'limit' || why === 'off') { undo(why); return; }
      if (err && err.data && typeof err.data.left === 'number') chat.left = err.data.left;
      var code = err && err.error;
      undo(null, Object.prototype.hasOwnProperty.call(HELD, code) ? HELD[code]
        : code === 'no_answer' ? 'That didn’t reach mediaman. Your words are back in the box, so you can send them again.'
          : MM.api.messageOf(err, 'That didn’t reach mediaman. Try again.'));
    });
  }

  /* A changed note: a rewrite under way, or why none started. */
  function rewriting(data) {
    if (portraitJson) {
      portraitJson.updating = !!(data && data.updating);
      portraitJson.updating_by = (data && data.updating_by) || null;
      portraitJson.held = (data && data.held) || null;
      if (typeof note === 'string') portraitJson.note = note;
    }
    if (data && data.updating) {
      polls = 0;
      follow();
      say('mediaman is rewriting your portrait. This takes about a minute.');
      if (root() && root().classList.contains('is-bare')) read();
    } else {
      setStrip({ state: 'refused', held: data && data.held });
    }
    publish();
  }

  function showNote() {
    var n = view.querySelector('#tp-note');
    if (!n) return;
    n.textContent = note || 'Nothing yet. Tell mediaman something and it keeps the gist here.';
    n.classList.toggle('is-none', !note);
  }

  if (form && box && go && line && log) {
    form.addEventListener('submit', function (e) { e.preventDefault(); talk(); });
    box.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      talk();
    });
    box.addEventListener('input', function () { problem = null; grow(); syncTell(); });
    box.addEventListener('focus', function () { openDock(); });
    all('.tp-tell__eg', dock).forEach(function (b) {
      b.addEventListener('click', function () { setBox(b.textContent); box.focus({ preventScroll: true }); });
    });
    dock.querySelector('.tp-dock__x').addEventListener('click', function () { closeDock({ mine: true }); });
    if (window.ResizeObserver) new ResizeObserver(lineReach).observe(dock);
    // The page's CSS lifts toasts while the line stands: a class on the page, kept true to the dock's
    // `hidden` and the pane's `is-on` wherever they change.
    var lift = function () {
      document.documentElement.classList.toggle('tp-line-up', !dock.hidden && view.classList.contains('is-on'));
    };
    var watch = new MutationObserver(lift);
    watch.observe(dock, { attributes: true, attributeFilter: ['hidden'] });
    watch.observe(view, { attributes: true, attributeFilter: ['class'] });
    lift();
    window.addEventListener('resize', lineReach);
    // Escape shuts the line first; the pane's own Escape waits for a key nothing took.
    dock.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && dock.classList.contains('is-open')) { e.preventDefault(); closeDock(); }
    });
  } else {
    dock = null;
  }

  /* ── The note's own form ── */

  (function () {
    var noteForm = view.querySelector('#taste-note-form');
    var input = view.querySelector('#taste-note');
    var save = view.querySelector('#taste-note-save');
    var count = view.querySelector('#taste-note-count');
    var result = view.querySelector('#taste-note-result');
    if (!noteForm || !input || !save || !result) return;
    var kept = input.value.trim();
    var saving = false;
    if (note === null) note = kept;
    // Changed elsewhere: shown here too, unless the person is writing something else.
    noteChanged = function (text) {
      if (input.value.trim() === kept && !saving) input.value = text;
      kept = text.trim();
      sync();
    };

    function sync() {
      if (count) count.textContent = input.value.length + ' of 600';
      save.setAttribute('aria-disabled', String(saving || input.value.trim() === kept));
    }

    function tell(text, bad) {
      result.className = 'tp-notef__said' + (bad ? ' is-err' : '');
      result.textContent = text;
    }

    input.addEventListener('input', function () { if (!saving) tell(''); sync(); });
    noteForm.addEventListener('submit', function (e) {
      e.preventDefault();
      if (saving || input.value.trim() === kept) return;
      saving = true;
      save.replaceChildren(el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), 'Saving…');
      sync();
      tell('');
      write('put', '/note', { note: input.value }).then(function (data) {
        saving = false;
        save.textContent = 'Save';
        kept = (data && typeof data.note === 'string' ? data.note : input.value).trim();
        note = kept;
        input.value = kept;
        sync();
        showNote();
        changed();
        tell(data && data.updating ? 'Saved. mediaman is rewriting your portrait from it, which takes about a minute.'
          : 'Saved. mediaman uses it at the next update, and in your picks and searches from now.');
        rewriting(data);
      }, function (err) {
        saving = false;
        save.textContent = 'Save';
        sync();
        tell(MM.api.messageOf(err, 'Couldn’t save your note. Try again in a moment.'), true);
      });
    });
    sync();
  })();

  /* ── A change made elsewhere: the check-in's ── */

  /* Read again whole: where each style stands, the note, the chat and the answers left, and a
     rewrite started there followed as this page's own. */
  var again = null;
  function refresh() {
    loadStyles();
    if (!timer) read().catch(function () {});
    if (chat.loaded && !chat.busy) loadChat();
  }
  document.addEventListener('mm:taste-changed', function () {
    if (telling) return;
    clearTimeout(again);
    again = setTimeout(refresh, 300);
  });

  /* ── Presses anywhere on the page ── */

  view.addEventListener('click', function (e) {
    var t = e.target;
    var steer = t.closest('[data-steer]');
    if (steer) { press(steer); return; }
    var tell = t.closest('[data-tell]');
    if (tell) { openDock(tell.getAttribute('data-tell') || undefined); return; }
    var show = t.closest('[data-show-style]');
    if (show) {
      var key = show.getAttribute('data-show-style');
      if (view.clientWidth < 820) closeDock({ to: view.querySelector('[data-style="' + key + '"] [data-steer]') });
      flash(key);
      return;
    }
    var mix = t.closest('[data-mix]');
    if (mix) { flash(mix.getAttribute('data-mix')); return; }
    if (t.closest('[data-status-x]')) { setStrip(null); return; }
    if (t.closest('[data-see-status]')) { seeStatus(); return; }
    if (t.closest('[data-retry]')) { loadStyles(); return; }
    if (t.closest('[data-checkin]')) { if (window.MMTasteCheckin) window.MMTasteCheckin.open(); return; }
    if (dock && dock.classList.contains('is-open') && !t.closest('.tp-dock')) closeDock();
  });

  function light(e) {
    var on = e.type === 'mouseover' || e.type === 'focusin';
    var a = on && e.target.closest && e.target.closest('[data-mix]');
    all('[data-mix]').forEach(function (n) { n.classList.toggle('is-lit', !!a && n.getAttribute('data-mix') === a.getAttribute('data-mix')); });
  }
  ['mouseover', 'mouseout', 'focusin', 'focusout'].forEach(function (t) { view.addEventListener(t, light); });

  /* ── Opening the view ── */

  var asked = false;
  var loaded = Promise.resolve();
  function opened() {
    if (asked) return;
    asked = true;
    loaded = loadChat();
  }

  /* From an answer it lands at the styles; any other way in, at the top. */
  function land() {
    var ask = window.MMWatch && window.MMWatch.ask;
    var fromAnswer = !!(ask && ask.tasteFromAnswer && ask.tasteFromAnswer());
    view.scrollTop = 0;
    if (!fromAnswer) return;
    Promise.all([loaded, ready]).then(function () {
      var to = view.querySelector('#tp-lanes') || view.querySelector('#tp-words');
      if (!to) return;
      requestAnimationFrame(function () {
        var top = to.getBoundingClientRect().top - view.getBoundingClientRect().top + view.scrollTop;
        view.scrollTo({ top: Math.max(0, top - 8), behavior: calm.matches ? 'auto' : 'smooth' });
      });
    });
  }

  document.addEventListener('mm:you-shown', function (e) {
    if (!e.detail || e.detail.view !== 'profile/taste') { closeDock(); return; }
    opened();
    land();
    var check = view.querySelector('[data-checkin]');
    if (check) check.hidden = !window.MMTasteCheckin;
  });

  var ready = Promise.all([
    loadStyles(),
    read().catch(function () {
      // Without the JSON the page stands as the server drew it, and an update under way is followed.
      if (root() && root().hasAttribute('data-updating')) follow();
    })
  ]);
  if (root() && root().hasAttribute('data-updating')) strip = { state: 'updating' };
  if (view.classList.contains('is-on')) opened();
})();
