/** Profile › What you like: the portrait mediaman made of the person's taste, its lanes and the
 *  styles offered beside them with more or less of each, and a word with mediaman about what to
 *  change. Opened from an answer, it lands at the lanes. Requires: core/api.js (MM.api),
 *  core/dom.js (MM.dom); watch/ask.js (MMWatch.ask), where loaded, says whose page this is and
 *  whether an answer opened it.
 *
 *   GET /api/account/taste             → the portrait's HTML (panes/_taste.html), data-made the time
 *                                        it was made, data-updating while an update is on its way
 *   GET /api/account/taste/styles      → {styles:[{key, name, anchors:[{title, poster}], choice,
 *                                        source: lane|offer|chosen}]}
 *   PUT /api/account/taste/styles/KEY  {choice: -1|0|1} → {key, choice}
 *   GET /api/account/taste/chat        → {messages:[{role: person|mediaman, text}], left, available}
 *   POST /api/account/taste/chat       {message} → {reply, note, choices, left}, or {status: limit|off}
 *   PUT /api/account/taste/note        {note} → {note, updating}: the note's own form, shown only
 *                                        while the chat cannot answer
 *
 *  Each change saved dispatches mm:taste-changed on document. The three writes carry the header
 *  X-Assist-Account, so a page left open of someone else's is refused.
 */
(function () {
  'use strict';

  var pane = document.querySelector('[data-you-group="profile"]');
  if (!pane || !window.MM || !MM.api || !MM.dom) return;
  var view = pane.querySelector('[data-view="profile/taste"]');
  if (!view) return;

  var URL_ = '/api/account/taste';
  var POLL_MS = 4000;
  var POLLS = 45; // three minutes: a model's answer takes one at most
  var SAVED_MS = 1800;
  var LAND_GAP = 8; // above the lanes' heading, once landed at it
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var polls = 0;
  var timer = null;
  var asked = false;

  function changed() { document.dispatchEvent(new CustomEvent('mm:taste-changed')); }

  /* Send a change with whose page this is, as search knows it: the server refuses it for another,
     and search then leaves the page. With nothing known it goes without, and is served. */
  function write(method, path, body) {
    var ask = window.MMWatch && window.MMWatch.ask;
    var known = !ask ? Promise.resolve() : ask.state() ? Promise.resolve() : ask.load();
    return known.then(function () {
      var who = ask && ask.state() && ask.state().account;
      return MM.api[method](URL_ + path, body, who ? { headers: { 'X-Assist-Account': who } } : {});
    }).catch(function (err) {
      if (err && err.error === 'other_account' && ask) ask.load();
      throw err;
    });
  }

  /* ── The portrait ── */

  var result = view.querySelector('#taste-note-result');

  function portrait() { return view.querySelector('#taste-portrait'); }

  function say(text, tone) {
    if (!result) return;
    result.className = 'me-msg' + (tone ? ' ' + tone : '');
    result.textContent = text;
  }

  /* The portrait as it is now, put in place of the one shown; whether it is still on its way. */
  function reload() {
    return fetch(URL_, { credentials: 'same-origin', headers: { Accept: 'text/html' } }).then(function (resp) {
      if (!resp.ok) throw new Error('not loaded');
      return resp.text();
    }).then(function (html) {
      var got = new DOMParser().parseFromString(html, 'text/html').querySelector('#taste-portrait');
      var old = portrait();
      if (!got || !old) return false;
      var fresh = document.importNode(got, true);
      var made = old.getAttribute('data-made') !== fresh.getAttribute('data-made');
      old.replaceWith(fresh);
      if (order.length) drawStyles();
      var still = fresh.hasAttribute('data-updating');
      if (made) {
        say('Updated from what you wrote.', 'ok');
        loadStyles();
      } else if (!still && old.hasAttribute('data-updating')) {
        say('Couldn’t update it this time. It’ll try again after the next library scan.');
      }
      return still;
    });
  }

  function poll() {
    clearTimeout(timer);
    if (polls >= POLLS) return;
    polls += 1;
    timer = setTimeout(function () {
      reload().then(function (still) { if (still) poll(); }, function () { poll(); });
    }, POLL_MS);
  }

  function follow() {
    polls = 0;
    reload().then(function (still) { if (still) poll(); }, function () { poll(); });
  }

  /* ── More of this, less of that ── */

  var steer = view.querySelector('#taste-styles');
  var lists = {
    main: view.querySelector('#taste-styles-list'),
    offers: view.querySelector('#taste-styles-offers'),
    chosen: view.querySelector('#taste-styles-chosen')
  };
  var more = view.querySelector('#taste-styles-more');
  var askedFor = view.querySelector('#taste-styles-asked');
  var said = view.querySelector('#taste-styles-said');
  var styles = {}; // key → the style as the server gave it, its choice kept up to date here
  var order = [];
  if (more) MM.dom.fold(more, view.querySelector('#taste-styles-more-toggle'));

  /* A poster only from the app itself: the server gives its own proxy's path. */
  function ownPath(url) { return typeof url === 'string' && /^\/(?![/\\])/.test(url); }

  function pics(s) {
    var shown = (s.anchors || []).filter(function (a) { return a && ownPath(a.poster); }).slice(0, 3);
    var stack = el('span', 'tp-style__pics', shown.map(function (a) {
      return el('span', 'tp-style__pic', el('img', null, null, { src: a.poster, alt: '', loading: 'lazy', decoding: 'async', 'data-broken-on-error': '' }));
    }), { 'aria-hidden': 'true' });
    if (!shown.length) {
      stack.classList.add('is-bare');
      stack.appendChild(icon('i-sparkles'));
    }
    return stack;
  }

  function like(s) {
    return (s.anchors || []).map(function (a) { return a && a.title; }).filter(Boolean).join(', ');
  }

  function row(s) {
    var key = s.key;
    var name = el('span', 'tp-style__name', s.name, { id: 'tp-style-' + order.indexOf(key) });
    var text = el('span', 'tp-style__text', [
      name,
      el('span', 'tp-style__like', like(s) || 'You told mediaman'),
      el('span', 'tp-style__saved', [icon('i-check'), 'Saved'], { 'aria-hidden': 'true' })
    ]);
    var li = el('li', 'tp-style', [pics(s), text, toggle(name.id)], { 'data-key': key });
    draw(li, s.choice);
    return li;
  }

  function draw(li, choice) {
    li.setAttribute('data-said', choice > 0 ? 'more' : choice < 0 ? 'less' : '');
    li.querySelectorAll('.tp-style__btn').forEach(function (b) {
      b.setAttribute('aria-pressed', String(Number(b.getAttribute('data-choice')) === choice));
    });
  }

  /* A lane of the portrait as one of the styles: its posters before its words, More and Less after,
     and a tick for a moment in place of its share once a press is saved. */
  function lane(li, s) {
    if (!li.querySelector('.tp-style__say')) {
      var name = li.querySelector('.tp-lane__name');
      var top = li.querySelector('.tp-lane__top');
      var text = li.querySelector('.tp-lane__text');
      if (!name || !top || !text) return false;
      var share = top.querySelector('.tp-lane__share');
      top.appendChild(el('span', 'tp-lane__state', [
        share,
        el('span', 'tp-lane__saved', [icon('i-check'), 'Saved'], { 'aria-hidden': 'true' })
      ]));
      li.insertBefore(pics(s), text);
      li.appendChild(toggle(name.id));
      li.classList.add('has-say');
    }
    draw(li, s.choice);
    return true;
  }

  function toggle(labelledBy) {
    var less = el('button', 'tp-style__btn', icon('i-minus'), {
      type: 'button', 'data-choice': '-1', 'aria-label': 'Less of this', title: 'Less of this'
    });
    var plus = el('button', 'tp-style__btn', icon('i-plus'), {
      type: 'button', 'data-choice': '1', 'aria-label': 'More of this', title: 'More of this'
    });
    return el('span', 'tp-style__say', [less, plus], { role: 'group', 'aria-labelledby': labelledBy });
  }

  var ROWS = '.tp-style[data-key], .tp-lane[data-key]';

  function rowOf(key) {
    var found = null;
    view.querySelectorAll(ROWS).forEach(function (li) { if (li.getAttribute('data-key') === key) found = li; });
    return found;
  }

  /* The lanes take their own styles; the rest are listed below them, the offers folded away. */
  function drawStyles() {
    var by = { lane: [], offer: [], chosen: [] };
    order.forEach(function (key) {
      var s = styles[key];
      (by[s.source] || by.chosen).push(s);
    });
    var shown = portrait();
    var put = {};
    if (shown) {
      shown.querySelectorAll('.tp-lane[data-key]').forEach(function (li) {
        var s = styles[li.getAttribute('data-key')];
        if (s && s.source === 'lane' && lane(li, s)) put[s.key] = true;
      });
    }
    var rest = by.lane.filter(function (s) { return !put[s.key]; });
    var laned = rest.length || Object.keys(put).length;
    var main = laned ? rest : by.offer;
    var offers = laned ? by.offer : [];
    lists.main.replaceChildren.apply(lists.main, main.map(row));
    lists.offers.replaceChildren.apply(lists.offers, offers.map(row));
    lists.chosen.replaceChildren.apply(lists.chosen, by.chosen.map(row));
    more.hidden = !offers.length;
    lists.main.hidden = !main.length;
    askedFor.hidden = !by.chosen.length;
    steer.hidden = !main.length && !offers.length && !by.chosen.length;
  }

  function take(list) {
    styles = {};
    order = [];
    (Array.isArray(list) ? list : []).forEach(function (s) {
      if (!s || typeof s.key !== 'string' || !s.key || typeof s.name !== 'string' || styles[s.key]) return;
      s.choice = s.saved = s.choice > 0 ? 1 : s.choice < 0 ? -1 : 0;
      styles[s.key] = s;
      order.push(s.key);
    });
  }

  function loadStyles() {
    if (!steer) return Promise.resolve();
    return MM.api.get(URL_ + '/styles').then(function (data) {
      take(data && data.styles);
      drawStyles();
    }, function () { /* Without its styles the view stays as it was. */ });
  }

  /* Saved: a tick in place of its titles a moment, and said to a screen reader. */
  function saved(li, s) {
    li.classList.add('is-saved');
    clearTimeout(li._saved);
    li._saved = setTimeout(function () { li.classList.remove('is-saved'); }, SAVED_MS);
    said.textContent = s.choice > 0 ? 'More of ' + s.name + '. Saved.'
      : s.choice < 0 ? 'Less of ' + s.name + '. Saved.' : s.name + ': cleared.';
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
      var li = rowOf(key);
      if (li) saved(li, s);
      changed();
    }, function (err) {
      sending[key] = false;
      s.choice = s.saved;
      var li = rowOf(key);
      if (li) draw(li, s.choice);
      said.textContent = '';
      if (window.UIFeedback) UIFeedback.toast(MM.api.messageOf(err, 'Couldn’t save that. Try again.'), { variant: 'error' });
    });
  }

  if (steer) {
    view.addEventListener('click', function (e) {
      var button = e.target.closest('.tp-style__btn');
      if (!button) return;
      var li = button.closest(ROWS);
      var s = li && styles[li.getAttribute('data-key')];
      if (!s) return;
      var pressed = Number(button.getAttribute('data-choice'));
      s.choice = s.choice === pressed ? 0 : pressed;
      draw(li, s.choice);
      send(s.key);
    });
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
        order.push(c.key);
      }
      s.choice = s.saved = choice;
    });
    drawStyles();
  }

  /* ── A word with mediaman ── */

  var chat = view.querySelector('#taste-chat');
  var log = view.querySelector('#taste-chat-log');
  var chatForm = view.querySelector('#taste-chat-form');
  var inp = view.querySelector('#taste-chat-inp');
  var sendBtn = view.querySelector('#taste-chat-send');
  var state = view.querySelector('#taste-chat-state');
  var noteForm = view.querySelector('#taste-note-form');
  var waiting = false;
  var shut = null; // 'limit' or 'off' once it cannot answer
  var note = null;
  var count = null; // answers left today, once known
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  var SHUT = {
    limit: 'No AI answers left today. Your styles above still count, and you can talk again tomorrow.',
    off: 'AI is off, so mediaman can’t talk this through. You can still leave it a note.'
  };

  /* Why a message was not taken now, though it may be in a moment: the words stay to send again. */
  var HELD = {
    running: 'Your search is still being answered. Send this once it’s done.',
    chatting: 'mediaman is still answering another message. Try again in a moment.',
    busy: 'AI is busy just now. Try again in a moment.',
    stopping: 'AI is busy just now. Try again in a moment.'
  };

  function mark() { return el('span', 'tp-chat__mark', icon('i-sparkles'), { 'aria-hidden': 'true' }); }

  function bubble(role, text, extra) {
    var mine = role === 'person';
    return el('li', 'tp-msg ' + (mine ? 'tp-msg--me' : 'tp-msg--mm') + (extra ? ' ' + extra : ''), [
      !mine && mark(),
      el('p', 'tp-msg__text', [el('span', 'sr-only', mine ? 'You: ' : 'mediaman: '), text])
    ]);
  }

  function intro() {
    return bubble('mediaman', 'Tell me what to change: a style you’ve gone off, or something you’d like more of. For example: “Less horror, and more anything set at sea.”', 'is-intro');
  }

  function down() {
    log.scrollTo({ top: log.scrollHeight, behavior: calm.matches ? 'auto' : 'smooth' });
  }

  function left(n) {
    if (typeof n === 'number') count = n;
    if (shut) return;
    state.className = 'yo-note tp-chat__state';
    state.textContent = count != null ? count + ' left today' : '';
  }

  function close(why) {
    shut = why;
    chat.classList.add('is-shut', 'is-' + why);
    inp.readOnly = true;
    inp.setAttribute('aria-disabled', 'true');
    state.className = 'yo-note tp-chat__state is-shut';
    state.textContent = SHUT[why];
    sendBtn.setAttribute('aria-disabled', 'true');
    if (why === 'off' && noteForm) noteForm.hidden = false;
  }

  function ready() {
    if (shut) return;
    var empty = !inp.value.trim();
    sendBtn.setAttribute('aria-disabled', String(empty || waiting));
  }

  function grow() {
    inp.style.height = '';
    inp.style.height = Math.min(inp.scrollHeight, 132) + 'px';
  }

  function loadChat() {
    if (!chat) return Promise.resolve();
    return MM.api.get(URL_ + '/chat').then(function (data) {
      var messages = (data && Array.isArray(data.messages)) ? data.messages : [];
      var drawn = messages.filter(function (m) {
        return m && (m.role === 'person' || m.role === 'mediaman') && typeof m.text === 'string' && m.text;
      }).map(function (m) { return bubble(m.role, m.text); });
      log.replaceChildren.apply(log, drawn.length ? drawn : [intro()]);
      chat.hidden = false;
      if (data && data.available === false) close('off');
      else if (data && data.left === 0) close('limit');
      else left(data && data.left);
      log.scrollTop = log.scrollHeight;
      ready();
    }, function () {
      // No chat to have: the note's own form takes its place.
      chat.hidden = true;
      if (noteForm) noteForm.hidden = false;
    });
  }

  function talk() {
    var text = inp.value.trim();
    if (!text || waiting || shut) return;
    waiting = true;
    var mine = bubble('person', text);
    var typing = el('li', 'tp-msg tp-msg--mm tp-msg--typing', [
      mark(),
      el('p', 'tp-msg__text', [el('span', 'sr-only', 'mediaman is answering'), el('span', 'tp-dots', [el('i'), el('i'), el('i')], { 'aria-hidden': 'true' })])
    ]);
    var hello = log.querySelector('.is-intro');
    log.appendChild(mine);
    log.appendChild(typing);
    inp.value = '';
    grow();
    ready();
    down();

    function undo(why) {
      mine.remove();
      typing.remove();
      // A value set from code skips maxlength; the server refuses more.
      inp.value = (inp.value ? text + '\n' + inp.value : text).slice(0, inp.maxLength > 0 ? inp.maxLength : 500);
      grow();
      waiting = false;
      if (why) close(why);
      ready();
    }

    write('post', '/chat', { message: text }).then(function (data) {
      if (data && (data.status === 'limit' || data.status === 'off')) { undo(data.status); return; }
      waiting = false;
      typing.remove();
      if (hello) hello.remove();
      if (data && typeof data.reply === 'string' && data.reply) log.appendChild(bubble('mediaman', data.reply));
      down();
      var noted = data && typeof data.note === 'string' && data.note !== note;
      if (noted) note = data.note;
      var choices = data && Array.isArray(data.choices) ? data.choices : [];
      apply(choices);
      if (data && data.left === 0) close('limit');
      else left(data && data.left);
      ready();
      if (noted || choices.length) changed();
      if (noted) follow();
    }, function (err) {
      var why = err && err.data && err.data.status;
      if (why === 'limit' || why === 'off') { undo(why); return; }
      undo();
      state.className = 'yo-note tp-chat__state is-err';
      var code = err && err.error;
      state.textContent = Object.prototype.hasOwnProperty.call(HELD, code) ? HELD[code]
        : MM.api.messageOf(err, 'That didn’t reach mediaman. Try again.');
    });
  }

  if (chat && log && chatForm && inp && sendBtn && state) {
    chatForm.addEventListener('submit', function (e) { e.preventDefault(); talk(); });
    inp.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      talk();
    });
    inp.addEventListener('input', function () {
      grow();
      ready();
      if (state.classList.contains('is-err')) left();
    });
  } else {
    chat = null;
  }

  /* ── The note's own form ── */

  (function () {
    var form = noteForm;
    var input = view.querySelector('#taste-note');
    var save = view.querySelector('#taste-note-save');
    if (!form || !input || !save || !result) return;
    var kept = input.value.trim();
    var saving = false;
    note = kept;

    /* Never `disabled` once the page is up: Save has the focus when it is saved, and a disabled
       button would drop it to the page. */
    function sync() {
      save.disabled = false;
      if (input.value.trim() !== kept) save.removeAttribute('aria-disabled');
      else save.setAttribute('aria-disabled', 'true');
    }

    function busy(on) {
      saving = on;
      if (on) {
        save.setAttribute('aria-disabled', 'true');
        save.textContent = '';
        var spinner = document.createElement('span');
        spinner.className = 'btn-spinner';
        spinner.setAttribute('aria-hidden', 'true');
        save.appendChild(spinner);
        save.appendChild(document.createTextNode('Saving…'));
      } else {
        save.textContent = 'Save';
      }
    }

    input.addEventListener('input', function () {
      if (saving) return;
      say('');
      sync();
    });

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (saving || input.value.trim() === kept) return;
      busy(true);
      say('');
      write('put', '/note', { note: input.value }).then(function (data) {
        busy(false);
        kept = (data && typeof data.note === 'string' ? data.note : input.value).trim();
        note = kept;
        input.value = kept;
        sync();
        changed();
        if (data && data.updating) {
          say('Saved. Updating what mediaman thinks you like…', 'ok');
          follow();
        } else {
          say('Saved. It’s used at the next update.', 'ok');
        }
      }, function (err) {
        busy(false);
        sync();
        say(MM.api.messageOf(err, 'Couldn’t save that. Try again.'), 'err');
      });
    });

    sync();
  })();

  /* Its styles and its chat are asked for when the view is first opened, not with Profile. */
  var loaded = Promise.resolve();
  function opened() {
    if (asked) return;
    asked = true;
    loaded = Promise.all([loadStyles(), loadChat()]);
  }

  /* From an answer it lands at the lanes, or at the styles where there are none; any other way in,
     at the top. */
  function land() {
    var ask = window.MMWatch && window.MMWatch.ask;
    var fromAnswer = !!(ask && ask.tasteFromAnswer && ask.tasteFromAnswer());
    view.scrollTop = 0;
    if (!fromAnswer) return;
    // Once what is below has come in, so the view is as long as it will be.
    loaded.then(function () {
      var head = view.querySelector('#taste-lanes-head');
      if (head) scrollTo(head);
      else if (steer && !steer.hidden) scrollTo(steer);
    });
  }

  function scrollTo(node) {
    requestAnimationFrame(function () {
      var top = node.getBoundingClientRect().top - view.getBoundingClientRect().top + view.scrollTop;
      view.scrollTo({ top: Math.max(0, top - LAND_GAP), behavior: calm.matches ? 'auto' : 'smooth' });
    });
  }

  document.addEventListener('mm:you-shown', function (e) {
    if (!e.detail || e.detail.view !== 'profile/taste') return;
    opened();
    land();
  });
  if (view.classList.contains('is-on')) opened();

  var shown = portrait();
  if (shown && shown.hasAttribute('data-updating')) poll();
})();
