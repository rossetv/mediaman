/** Profile › What you like: the check-in. When mediaman has made the person a new portrait it
 *  walks them through it one card at a time: how it sees them, each of their styles (Less, About
 *  right or More), the styles offered beside them, what tends to miss, a word in their own words,
 *  and what this visit changed. It opens by itself as the person arrives on the page with a
 *  portrait they have not been through, and from the page's button through MMTasteCheckin.open();
 *  once closed, that portrait counts as seen, on every device. Requires: core/api.js (MM.api),
 *  core/dom.js (MM.dom); modal-a11y.js (MM.inertPage), ui-feedback.js (UIFeedback), watch/you.js (MM.you)
 *  and watch/ask.js (MMWatch.ask), where loaded.
 *
 *   mm:taste-portrait on document     detail: what GET /api/account/taste/portrait gives
 *   GET  /api/account/taste/portrait  → {available, portrait: null | {made_at, made, summary,
 *                                        lanes:[{key, name, share, loves, was_share, new, choice,
 *                                        anchors:[{title, poster}]}], offers:[{key, name, choice,
 *                                        anchors}], avoid, stretch:{note}},
 *                                        updating, held: null | {reason, next_at}, seen_made_at,
 *                                        note, left}
 *   PUT  /api/account/taste/styles/K  {choice: -1|0|1}
 *   POST /api/account/taste/chat      {message} → {status, reply, note, choices, left, updating, held}
 *   PUT  /api/account/taste/note      {note} → {note, updating, held}
 *   PUT  /api/account/taste/seen      {made_at}
 *
 *  Each change saved dispatches mm:taste-changed on document, as the page's own do.
 */
(function () {
  'use strict';

  if (window.MMTasteCheckin || !window.MM || !MM.api || !MM.dom) return;

  var URL_ = '/api/account/taste';
  var HOP_MS = 520;      // an answer is seen lit this long before the next card comes
  var HOP_AGAIN_MS = 260;
  var OUT_MS = 200;      // the dialog's fade, as --dur
  var SAY_MAX = 500;
  var NOTE_MAX = 600;
  var EXAMPLES = ['More stories set at sea', 'I’ve gone off sitcoms lately', 'Less superhero stuff, more heists'];
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  var data = null;       // the latest portrait, as the page or the API gave it
  var asked = null;      // the made_at the check-in last opened by itself for
  var opening = false;
  var dlg = null;
  var steps = [];
  var at = 0;
  var hop = null;
  var opener = null;
  var wrong = [];
  var before = {};       // style key → its choice as the check-in opened
  var choices = {};      // style key → its choice now
  var sent = {};         // style key → its choice as the server last took it
  var queue = {};
  var names = {};
  var visit = null;
  var walk = null;       // the portrait the open check-in walks through

  /* ── Helpers ── */

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function ico(name) { return MM.dom.icon(name).outerHTML; }
  function changed() { document.dispatchEvent(new CustomEvent('mm:taste-changed')); }
  function say(text) {
    var live = dlg && dlg.querySelector('[data-ck-live]');
    if (!live) return;
    live.textContent = '';
    setTimeout(function () { live.textContent = text; }, 30);
  }
  function toast(text) { if (window.UIFeedback) UIFeedback.toast(text, { variant: 'error' }); }

  /* Send a change with whose page this is, as the page does: the server refuses it for another. */
  function write(method, path, body) {
    var ask = window.MMWatch && window.MMWatch.ask;
    var known = !ask ? Promise.resolve() : ask.state() ? Promise.resolve() : ask.load();
    return known.then(function () {
      var who = ask && ask.state() && ask.state().account;
      return MM.api[method](URL_ + path, body, who ? { headers: { 'X-Assist-Account': who } } : {});
    });
  }

  function load() {
    return MM.api.get(URL_ + '/portrait').then(function (d) {
      if (!data) data = d;
      return data;
    }, function () { return data; });
  }

  function clock(d) { return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }
  function when(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return '';
    var days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date(Date.now()).setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'at ' + clock(d);
    if (days === 1) return 'tomorrow at ' + clock(d);
    return 'on ' + MM.dom.day(d) + ' at ' + clock(d);
  }

  function poster(a) {
    a = a || {};
    if (a.poster) return '<span class="ck-pp" title="' + esc(a.title) + '"><img src="' + esc(a.poster) + '" alt="" decoding="async"></span>';
    return '<span class="ck-pp" data-noart title="' + esc(a.title) + '"><span class="ck-pp__name">' + esc(a.title) + '</span></span>';
  }
  function anchorsOf(st) { return st && st.anchors && st.anchors.length ? st.anchors : [{ title: st ? st.name : '', poster: null }]; }
  function withArt(list) {
    for (var i = 0; i < list.length; i++) {
      var a = list[i] && list[i].anchors;
      for (var j = 0; a && j < a.length; j++) if (a[j].poster) return a[j];
    }
    return null;
  }

  /* The summary's first sentence is the card's heading; the rest is its text. */
  function split(summary) {
    var s = String(summary || ''), cut = s.indexOf('. ');
    return cut < 0 ? [s, ''] : [s.slice(0, cut + 1), s.slice(cut + 2)];
  }

  /* ── The cards ── */

  function plan() {
    var p = walk, list = [{ kind: 'cover' }];
    (p.lanes || []).forEach(function (l) { list.push({ kind: 'lane', lane: l }); });
    if ((p.offers || []).length) list.push({ kind: 'offers' });
    if ((p.avoid || []).length) list.push({ kind: 'avoid' });
    list.push({ kind: 'say' }, { kind: 'done' });
    return list;
  }

  function laneKick(l) {
    if (l.new) return 'New · ' + (l.share ? 'about ' + l.share + '% of what you watch' : 'a smaller part of what you watch');
    var kick = l.share ? 'About ' + l.share + '% of what you watch' : 'A smaller part of what you watch';
    if (l.was_share != null && l.share && l.was_share !== l.share) kick += ' · was ' + l.was_share + '%';
    return kick;
  }

  function offerSub(o) {
    var c = choices[o.key] || 0, bits = [];
    if (o.note) bits.push(esc(o.note));
    else if (o.anchors && o.anchors.length) bits.push(esc(o.anchors.map(function (a) { return a.title; }).join(', ')));
    if (c) bits.push('<i>' + (c > 0 ? 'You’d try it' : 'Not for you') + '</i>');
    return bits.join(' · ');
  }

  function rowHTML(o) {
    return '<li class="ck-row" data-style="' + esc(o.key) + '" data-choice="0"><span class="ck-row__pics" aria-hidden="true">' +
      anchorsOf(o).slice(0, 2).map(poster).join('') + '</span><span class="ck-row__text"><b>' + esc(o.name) + '</b><small data-sub="' + esc(o.key) + '">' + offerSub(o) + '</small></span>' +
      '<span class="ck-row__steer" role="group" aria-label="' + esc(o.name) + '">' +
      '<button type="button" class="ck-rb" data-steer="' + esc(o.key) + '" data-want="-1" aria-pressed="false" aria-label="Not for me: ' + esc(o.name) + '">' + ico('i-minus') + '</button>' +
      '<button type="button" class="ck-rb" data-steer="' + esc(o.key) + '" data-want="1" aria-pressed="false" aria-label="I’d try ' + esc(o.name) + '">' + ico('i-plus') + '</button></span></li>';
  }

  function stepHTML(s) {
    var p = walk, lanes = p.lanes || [];
    if (s.kind === 'cover') {
      var words = split(p.summary);
      return {
        cls: 'is-cover', art: withArt(lanes),
        html: '<div class="ck-art" aria-hidden="true">' + lanes.slice(0, 3).map(function (l) { return poster(anchorsOf(l)[0]); }).join('') + '</div>' +
          '<div class="ck-words"><p class="ck-kick">Check-in · about a minute</p><h2 class="ck-title" id="ck-title">' + esc(words[0]) + '</h2>' +
          (words[1] ? '<p class="ck-text">' + esc(words[1]) + '</p>' : '') +
          '<p class="ck-ask">That is how mediaman sees you' + (p.made ? ', as of ' + esc(p.made) : '') + '. Next, each of your styles in turn: say whether it is right.</p></div>'
      };
    }
    if (s.kind === 'lane') {
      var l = s.lane;
      return {
        art: withArt([l]), key: l.key,
        html: '<div class="ck-art" aria-hidden="true">' + anchorsOf(l).slice(0, 3).map(poster).join('') + '</div>' +
          '<div class="ck-words"><p class="ck-kick">' + esc(laneKick(l)) + '</p><h2 class="ck-title" id="ck-title">' + esc(l.name) + '</h2>' +
          (l.loves ? '<p class="ck-text">' + esc(l.loves) + '</p>' : '') +
          '<p class="ck-ask" id="ck-ask">How much of this do you want?</p><div class="ck-pick" role="radiogroup" aria-labelledby="ck-ask">' +
          [[-1, 'i-minus', 'Less'], [0, 'i-check', 'About right'], [1, 'i-plus', 'More']].map(function (o) {
            return '<button type="button" role="radio" data-steer="' + esc(l.key) + '" data-want="' + o[0] + '" aria-checked="false">' + ico(o[1]) + o[2] + '</button>';
          }).join('') + '</div></div>'
      };
    }
    if (s.kind === 'offers') {
      return {
        cls: 'is-plain', art: withArt(p.offers) || withArt(lanes),
        html: '<div class="ck-words"><p class="ck-kick">Outside your usual</p><h2 class="ck-title" id="ck-title">Would you try any of these?</h2>' +
          (p.stretch && p.stretch.note ? '<p class="ck-text">' + esc(p.stretch.note) + '</p>' : '') +
          '<ul class="ck-list">' + p.offers.map(rowHTML).join('') + '</ul></div>'
      };
    }
    if (s.kind === 'avoid') {
      return {
        cls: 'is-plain', art: withArt(lanes.slice(1)) || withArt(lanes),
        html: '<div class="ck-words"><p class="ck-kick">Tends to miss with you</p><h2 class="ck-title" id="ck-title">Is any of this wrong?</h2>' +
          '<p class="ck-text">Worked out from what you stop watching and rate down. Press any that isn’t true, and mediaman is told on the next card.</p>' +
          '<div class="ck-chips" role="group" aria-label="Press what is wrong">' + p.avoid.map(function (a) {
            return '<button type="button" class="ck-chip" data-wrong="' + esc(a) + '" aria-pressed="' + (wrong.indexOf(a) >= 0) + '"><s>' + esc(a) + '</s></button>';
          }).join('') + '</div></div>'
      };
    }
    if (s.kind === 'say') {
      var off = !data.available;
      return {
        cls: 'is-plain', art: withArt(lanes.slice(2)) || withArt(lanes),
        html: '<div class="ck-words"><p class="ck-kick">In your words</p><h2 class="ck-title" id="ck-title">Anything else mediaman should know?</h2>' +
          '<p class="ck-text">' + (off ? 'The AI is off for now, so this is a plain note. Save it, and it counts from your next picks.'
            : 'What you are in the mood for, what you have gone off, what it got wrong. It counts above everything mediaman works out for itself.') + '</p>' +
          '<div class="ck-say">' + (off ? noteHTML() : '<ol class="ck-said" hidden></ol>' + tellHTML()) + '</div></div>'
      };
    }
    return {
      cls: 'is-plain', art: withArt(lanes),
      html: '<div class="ck-words"><p class="ck-kick">Done</p><h2 class="ck-title" id="ck-title">That’s you, for now.</h2><div class="ck-sum-wrap" data-ck-sum>' + sumHTML() + '</div></div>'
    };
  }

  /* ── In your words ── */

  function tellHTML() {
    return '<form class="ck-tell" novalidate><div class="ck-tell__ex" role="group" aria-label="For example"' + (wrong.length ? ' hidden' : '') + '>' +
      EXAMPLES.map(function (e) { return '<button type="button" class="ck-chip ck-tell__eg">' + esc(e) + '</button>'; }).join('') + '</div>' +
      '<div class="ck-tell__box"><span class="ck-tell__spark">' + ico('i-sparkles') + '</span>' +
      '<textarea class="ck-tell__in" rows="1" maxlength="' + SAY_MAX + '" aria-label="Tell mediaman about your taste" placeholder="Tell mediaman, in your own words"></textarea>' +
      '<button type="submit" class="ck-tell__go" aria-label="Send">' + ico('i-arrow-up') + '</button></div>' +
      '<p class="ck-tell__line" aria-live="polite"></p></form>';
  }

  function noteHTML() {
    return '<form class="ck-note" novalidate><label class="ck-note__label" for="ck-note-in">Your note</label>' +
      '<textarea class="ck-note__in inp" id="ck-note-in" rows="4" maxlength="' + NOTE_MAX + '" placeholder="For example: I’ve gone off horror, and I love anything set at sea."></textarea>' +
      '<div class="ck-note__foot"><span class="ck-note__count"></span><button type="submit" class="btn btn--secondary">Save</button></div>' +
      '<p class="ck-note__said" role="status"></p></form>';
  }

  function wrongWords() {
    return wrong.length ? 'Actually, I do like ' + wrong.map(function (w) { return w.toLowerCase(); }).join(' and ') + '.' : '';
  }

  function grow(box) {
    box.style.height = 'auto';
    box.style.height = Math.min(box.scrollHeight, 5 * 22 + 4) + 'px';
  }

  function drawTell() {
    var form = dlg && dlg.querySelector('.ck-tell');
    if (!form) return;
    var box = form.querySelector('textarea'), line = form.querySelector('.ck-tell__line'), go = form.querySelector('.ck-tell__go');
    var limit = visit.left <= 0, n = box.value.length, words, tone = '';
    if (visit.busy) words = 'Answering. This takes a few seconds.';
    else if (visit.problem === 'no_answer') { words = 'That didn’t reach mediaman. Your words are back in the box, so you can send them again.'; tone = 'bad'; }
    else if (limit) { words = 'No answers left today. What you typed is kept, and you can send it tomorrow.'; tone = 'wait'; }
    else words = visit.left + (visit.left === 1 ? ' answer' : ' answers') + ' left today, shared with AI search' + (n > 400 ? ' · ' + n + ' of ' + SAY_MAX : '');
    if (line.textContent !== words) line.textContent = words;
    line.dataset.tone = tone;
    form.classList.toggle('is-busy', visit.busy);
    box.readOnly = visit.busy;
    go.disabled = visit.busy || limit || !box.value.trim();
    var ex = form.querySelector('.ck-tell__ex');
    ex.classList.toggle('is-off', visit.busy || limit);
    drawSaid();
  }

  function drawSaid() {
    var list = dlg && dlg.querySelector('.ck-said');
    if (!list) return;
    var x = visit.said;
    if (!x) { list.hidden = true; list.innerHTML = ''; long(); return; }
    var h = '<li class="ck-said__x"><p class="ck-said__you"><span class="sr-only">You said: </span>' + esc(x.you) + '<time>Just now</time></p>';
    if (x.reply == null) {
      h += '<p class="ck-said__mm is-answering" role="status">' + ico('i-sparkles') + '<span>mediaman is reading that<i class="ck-said__dots" aria-hidden="true"><i></i><i></i><i></i></i></span></p>';
    } else {
      h += '<p class="ck-said__mm">' + ico('i-sparkles') + '<span><span class="sr-only">mediaman: </span>' + esc(x.reply) + '</span></p>';
      var chips = x.choices.map(function (c) { return gotHTML(c.choice, c.name); }).join('');
      if (x.noteChanged) chips += '<span class="ck-got ck-got--note">' + ico('i-pencil') + '<span>Kept in your words</span></span>';
      if (chips) h += '<p class="ck-said__got"><span class="sr-only">This changed: </span>' + chips + '</p>';
    }
    list.innerHTML = h + '</li>';
    list.hidden = false;
    long();
  }

  function gotHTML(choice, name) {
    return '<span class="ck-got ck-got--' + (choice > 0 ? 'more' : choice < 0 ? 'less' : 'none') + '">' + ico(choice > 0 ? 'i-plus' : choice < 0 ? 'i-minus' : 'i-check') +
      '<b>' + (choice > 0 ? 'More' : choice < 0 ? 'Less' : 'About right') + '</b><span>' + esc(name) + '</span></span>';
  }

  function send(form) {
    var box = form.querySelector('textarea');
    var text = box.value.replace(/\s+/g, ' ').trim().slice(0, SAY_MAX);
    if (!text || visit.busy || visit.left <= 0) return;
    visit.busy = true;
    visit.problem = null;
    visit.said = { you: text, reply: null };
    visit.draft = '';
    box.value = '';
    grow(box);
    drawTell();
    say('Sent. mediaman is answering.');
    write('post', '/chat', { message: text }).then(function (r) {
      visit.busy = false;
      if (r.status === 'off' || r.status === 'limit') {
        visit.said = null;
        visit.draft = text;
        if (r.status === 'off') { data.available = false; if (dlg && steps[at].kind === 'say') show(at); return; }
        visit.left = 0;
        putBack(text);
        return;
      }
      if (typeof r.left === 'number') visit.left = r.left;
      var noteChanged = typeof r.note === 'string' && r.note !== (data.note || '');
      if (noteChanged) { data.note = r.note; visit.note = true; }
      var got = (r.choices || []).filter(function (c) { return c && c.key; });
      got.forEach(function (c) {
        if (!(c.key in before)) before[c.key] = 0;
        names[c.key] = names[c.key] || c.name;
        choices[c.key] = sent[c.key] = c.choice;
      });
      rewriteFrom(r);
      visit.said = { you: text, reply: r.reply || '', choices: got, noteChanged: noteChanged };
      sync();
      drawTell();
      say('mediaman: ' + (r.reply || ''));
      changed();
    }, function (err) {
      visit.busy = false;
      visit.said = null;
      visit.draft = text;
      visit.problem = 'no_answer';
      if (err && err.data && typeof err.data.left === 'number') visit.left = err.data.left;
      putBack(text);
      say('That didn’t reach mediaman. Your words are back in the box.');
    });
  }

  function putBack(text) {
    var box = dlg && dlg.querySelector('.ck-tell textarea');
    if (box && !box.value) { box.value = text; grow(box); }
    drawTell();
  }

  function drawNote() {
    var form = dlg && dlg.querySelector('.ck-note');
    if (!form) return;
    var box = form.querySelector('textarea');
    form.querySelector('.ck-note__count').textContent = box.value.length + ' of ' + NOTE_MAX;
    form.querySelector('button[type="submit"]').disabled = form.classList.contains('is-saving') || box.value.trim() === (data.note || '');
  }

  function saveNote(form) {
    var box = form.querySelector('textarea'), btn = form.querySelector('button[type="submit"]'), said = form.querySelector('.ck-note__said');
    var text = box.value.replace(/\s+/g, ' ').trim().slice(0, NOTE_MAX);
    form.classList.add('is-saving');
    btn.textContent = 'Saving';
    drawNote();
    write('put', '/note', { note: text }).then(function (r) {
      var kept = typeof r.note === 'string' ? r.note : text;
      if (kept !== (data.note || '')) visit.note = true;
      data.note = kept;
      visit.draft = kept;
      rewriteFrom(r);
      said.textContent = r.updating ? 'Saved. mediaman is rewriting your portrait from it, which takes about a minute.'
        : 'Saved. It counts in your picks and searches from now.';
      changed();
    }, function (err) {
      toast(MM.api.messageOf(err, 'Couldn’t save your note. Try again in a moment.'));
    }).then(function () {
      form.classList.remove('is-saving');
      btn.textContent = 'Save';
      drawNote();
    });
  }

  /* ── What this visit changed, and what the rewrite is doing ── */

  function rewriteFrom(r) {
    if (r.updating) { visit.updating = true; visit.held = null; }
    else if (r.held && !visit.updating) visit.held = r.held;
  }

  function heldWords(h) {
    var next = h.next_at ? when(h.next_at) : '';
    var then = next ? 'The next can run ' + next + '.' : 'It catches up after the next library scan.';
    switch (h.reason) {
      case 'wait': return 'It was rewritten a short while ago. ' + then;
      case 'busy': return 'mediaman is busy with another just now. ' + then;
      case 'daily': return 'You’ve had today’s rewrites. ' + then;
      case 'site_daily': return 'mediaman has made all of today’s rewrites. ' + then;
      case 'off': return 'The AI is off for now. ' + then;
      default: return then;
    }
  }

  function statusHTML() {
    var line;
    if (visit.landed) line = ['i-check', 'Your portrait was rewritten from what you said', 'It shows on the page now.', ''];
    else if (visit.updating || data.updating) line = ['i-sparkles', 'Rewriting your portrait', 'About a minute; you don’t need to wait here.', ' is-working'];
    else {
      var held = visit.held || data.held;
      if (!held) return '';
      line = ['i-clock', 'Your portrait updates later', heldWords(held) + ' What you said counts from now.', ' is-held'];
    }
    return '<p class="ck-upd' + line[3] + '" role="status" data-ck-upd><span class="ck-orb">' + ico(line[0]) + '</span><span><b>' + esc(line[1]) + '.</b> ' + esc(line[2]) + '</span></p>';
  }

  function sumHTML() {
    var chips = Object.keys(choices).filter(function (k) { return choices[k] !== (before[k] || 0); }).map(function (k) { return gotHTML(choices[k], names[k] || k); });
    if (visit.note) chips.push('<span class="ck-got ck-got--note">' + ico('i-pencil') + '<span>Kept in your words</span></span>');
    return (chips.length
      ? '<p class="ck-text">This visit you asked for:</p><div class="ck-sum">' + chips.join('') + '</div><p class="ck-text">It counts from your next picks and your next search. Nothing to wait for.</p>'
      : '<p class="ck-text ck-sum__none">Nothing changed this time: mediaman had you about right. Your picks carry on as they were.</p>') +
      statusHTML();
  }

  function drawSum() {
    var sum = dlg && dlg.querySelector('[data-ck-sum]');
    if (sum) { sum.innerHTML = sumHTML(); long(); }
  }

  /* ── More and Less ── */

  function sync() {
    if (!dlg) return;
    Array.prototype.forEach.call(dlg.querySelectorAll('[data-steer]'), function (b) {
      var on = (choices[b.dataset.steer] || 0) === Number(b.dataset.want);
      if (b.getAttribute('role') === 'radio') { b.setAttribute('aria-checked', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1; }
      else b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    Array.prototype.forEach.call(dlg.querySelectorAll('[data-style]'), function (n) { n.dataset.choice = String(choices[n.dataset.style] || 0); });
    var offers = walk.offers || [];
    Array.prototype.forEach.call(dlg.querySelectorAll('[data-sub]'), function (n) {
      var o = offers.filter(function (x) { return x.key === n.dataset.sub; })[0];
      if (o) n.innerHTML = offerSub(o);
    });
  }

  /* Shown at once; each style's presses reach the server in order, and one that fails is undone. */
  function steer(key, want) {
    var was = choices[key] || 0;
    if (want === was) return;
    choices[key] = want;
    sync();
    queue[key] = (queue[key] || Promise.resolve()).then(function () {
      var now = choices[key] || 0;
      if (now === (sent[key] || 0)) return;
      return write('put', '/styles/' + encodeURIComponent(key), { choice: now }).then(function () {
        sent[key] = now;
        changed();
      }, function (err) {
        if ((choices[key] || 0) === now) choices[key] = sent[key] || 0;
        sync();
        toast(MM.api.messageOf(err, 'Couldn’t save that, so nothing changed. Try again in a moment.'));
        say('Not saved. ' + (names[key] || '') + ' is as it was.');
      });
    });
  }

  function hopOn(ms) {
    clearTimeout(hop);
    var was = at;
    hop = setTimeout(function () { if (dlg && at === was) show(at + 1); }, ms);
  }

  /* ── The dialog ── */

  /* A card taller than its sheet fades at its foot until its end is reached. */
  function long() {
    var n = dlg && dlg.querySelector('.ck-step');
    if (!n) return;
    n.classList.toggle('is-long', n.scrollHeight > n.clientHeight + 2);
    n.classList.toggle('is-end', n.scrollTop + n.clientHeight >= n.scrollHeight - 2);
  }

  function show(n, back) {
    clearTimeout(hop);
    at = Math.max(0, Math.min(steps.length - 1, n));
    var s = steps[at], d = stepHTML(s), stage = dlg.querySelector('.ck__stage');
    stage.innerHTML = '<section class="ck-step ' + (d.cls || '') + (back ? ' is-back' : '') + '"' + (d.key ? ' data-style="' + esc(d.key) + '" data-choice="0"' : '') +
      ' aria-labelledby="ck-title" tabindex="-1">' + d.html + '</section>';
    var step = stage.firstElementChild;

    var bg = dlg.querySelector('.ck__bg'), src = d.art && d.art.poster, cur = bg.querySelector('img.is-on');
    if (src && (!cur || cur.getAttribute('src') !== src)) {
      var img = document.createElement('img');
      img.alt = '';
      img.src = src;
      bg.appendChild(img);
      requestAnimationFrame(function () {
        img.classList.add('is-on');
        if (cur) { cur.classList.remove('is-on'); setTimeout(function () { cur.remove(); }, calm.matches ? 0 : 400); }
      });
    }

    // The bar counts the cards between the cover and Done, as the hint does: none lit on the
    // cover, all on Done.
    var cards = steps.length - 2;
    Array.prototype.forEach.call(dlg.querySelectorAll('.ck__prog > i'), function (i, k) { i.className = k + 1 < at ? 'is-done' : k + 1 === at ? 'is-on' : ''; });
    dlg.querySelector('.ck__prog').setAttribute('aria-valuenow', Math.min(at, cards));

    var tell = stage.querySelector('.ck-tell');
    if (tell) {
      var box = tell.querySelector('textarea');
      box.value = visit.draft != null ? visit.draft : wrongWords();
      grow(box);
      drawTell();
    }
    var note = stage.querySelector('.ck-note');
    if (note) {
      var nbox = note.querySelector('textarea'), extra = wrongWords();
      nbox.value = visit.draft != null ? visit.draft : (data.note || '') + (extra && (data.note || '').indexOf(extra) < 0 ? ((data.note ? ' ' : '') + extra) : '');
      drawNote();
    }
    sync();

    var back_ = dlg.querySelector('[data-ck-back]'), next = dlg.querySelector('[data-ck-next]'), alt = dlg.querySelector('[data-ck-alt]'), hint = dlg.querySelector('.ck__hint');
    back_.hidden = at === 0;
    alt.hidden = !(s.kind === 'cover' || s.kind === 'done');
    alt.textContent = s.kind === 'cover' ? 'Not now' : 'See your picks';
    next.textContent = s.kind === 'cover' ? 'Start' : s.kind === 'done' ? 'Done' : s.kind === 'say' ? 'Finish' : 'Next';
    next.className = 'btn btn--lg ' + (s.kind === 'lane' ? 'watch-btn--grey' : 'watch-btn--play');
    var lanes = steps.filter(function (x) { return x.kind === 'lane'; }).length;
    hint.textContent = s.kind === 'lane' ? 'Card ' + at + ' of ' + cards : '';

    long();
    step.addEventListener('scroll', long, { passive: true });
    step.focus({ preventScroll: true });
    var title = stage.querySelector('#ck-title');
    say((s.kind === 'lane' ? 'Style ' + at + ' of ' + lanes + ': ' : '') + (title ? title.textContent : ''));
  }

  function build() {
    var p = walk = data.portrait;
    before = {}; choices = {}; sent = {}; queue = {}; names = {}; wrong = [];
    (p.lanes || []).concat(p.offers || []).forEach(function (s) { names[s.key] = s.name; before[s.key] = s.choice || 0; });
    Object.keys(before).forEach(function (k) { choices[k] = sent[k] = before[k]; });
    visit = { left: typeof data.left === 'number' ? data.left : 0, busy: false, problem: null, said: null, draft: null, note: false, updating: false, held: null, landed: false, madeAt: p.made_at };
    steps = plan();
    opener = document.activeElement;
    // Safari gives a pressed button no focus, and a check-in that opened by itself had no
    // trigger: the keyboard then goes back to the page's own button.
    if (!opener || !opener.matches('button, a[href], input, select, textarea, summary')) {
      opener = document.querySelector('[data-view="profile/taste"].is-on [data-checkin]') || opener;
    }

    dlg = document.createElement('dialog');
    dlg.className = 'ck';
    dlg.setAttribute('aria-label', 'Check-in: go through your portrait');
    dlg.innerHTML = '<div class="ck__veil" data-ck-close></div><div class="ck__card"><div class="ck__bg" aria-hidden="true"></div>' +
      '<header class="ck__top"><div class="ck__prog" role="progressbar" aria-label="Check-in progress" aria-valuemin="0" aria-valuemax="' + (steps.length - 2) + '">' + steps.slice(2).map(function () { return '<i></i>'; }).join('') + '</div>' +
      '<button type="button" class="ck__x" data-ck-close aria-label="Close the check-in">' + ico('i-xmark') + '</button></header><div class="ck__stage"></div>' +
      '<footer class="ck__foot"><button type="button" class="btn btn--lg btn--ghost" data-ck-back>Back</button><span class="ck__hint"></span><span class="ck__gap"></span>' +
      '<button type="button" class="btn btn--lg watch-btn--grey" data-ck-alt></button><button type="button" class="btn btn--lg watch-btn--play" data-ck-next></button></footer>' +
      '<p class="sr-only" aria-live="polite" data-ck-live></p></div>';
    wire(dlg);
    document.body.appendChild(dlg);
    dlg.showModal();
    if (MM.inertPage) MM.inertPage.hold(dlg);
    show(0);
    var mine = dlg;
    if (calm.matches) mine.classList.add('is-open');
    else requestAnimationFrame(function () { requestAnimationFrame(function () { mine.classList.add('is-open'); }); });
  }

  function open() {
    if (dlg || opening) return;
    opening = true;
    (data && data.portrait ? Promise.resolve(data) : load()).then(function (d) {
      if (d && d.portrait && !dlg) build();
    }).then(function () { opening = false; }, function () { opening = false; });
  }

  /* Closed any way, the portrait it walked through counts as seen, here and on every device, and
     so does the one its own rewrite made while it was open; any other that landed meanwhile is
     still to be checked in on. */
  function markSeen() {
    var p = visit && visit.landed && data && data.portrait ? data.portrait : walk;
    if (!p || !data || data.seen_made_at === p.made_at) return;
    data.seen_made_at = p.made_at;
    write('put', '/seen', { made_at: p.made_at }).catch(function () {});
  }

  function close(then) {
    if (!dlg) return;
    var n = dlg;
    dlg = null;
    clearTimeout(hop);
    n.classList.remove('is-open');
    markSeen();
    setTimeout(function () {
      if (n.open) n.close();
      n.remove();
      if (MM.inertPage) MM.inertPage.release(n);
      var back = opener && opener.isConnected && !opener.closest('[inert]') ? opener : document.querySelector('[data-view="profile/taste"].is-on');
      if (back && typeof back.focus === 'function') back.focus({ preventScroll: true });
      if (then) then();
    }, calm.matches ? 0 : OUT_MS);
  }

  function radios(from, dir) {
    var group = Array.prototype.slice.call(from.parentNode.querySelectorAll('[role="radio"]'));
    var to = group[(group.indexOf(from) + dir + group.length) % group.length];
    to.focus();
  }

  function wire(n) {
    n.addEventListener('cancel', function (e) { e.preventDefault(); if (n === dlg) close(); });
    n.addEventListener('keydown', function (e) {
      if (n !== dlg || e.isComposing) return;
      if (e.key === 'Escape') { e.preventDefault(); close(); return; }
      if (e.target.closest('textarea, input')) return;
      var radio = e.target.closest('[role="radio"]');
      if (radio && /^Arrow/.test(e.key)) { e.preventDefault(); radios(radio, e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 1); return; }
      if (e.key === 'ArrowRight' && at < steps.length - 1) { e.preventDefault(); show(at + 1); }
      else if (e.key === 'ArrowLeft' && at > 0) { e.preventDefault(); show(at - 1, true); }
    });
    n.addEventListener('click', function (e) {
      if (n !== dlg) return;
      var t = e.target;
      if (t.closest('[data-ck-close]')) return close();
      if (t.closest('[data-ck-back]')) return show(at - 1, true);
      if (t.closest('[data-ck-alt]')) {
        var done = steps[at].kind === 'done';
        return close(done && window.MM.you ? function () { MM.you.close(); } : null);
      }
      if (t.closest('[data-ck-next]')) return at === steps.length - 1 ? close() : show(at + 1);
      var pick = t.closest('.ck-pick > [role="radio"]');
      if (pick) {
        var want = Number(pick.dataset.want), again = (choices[pick.dataset.steer] || 0) === want;
        steer(pick.dataset.steer, want);
        return hopOn(again ? HOP_AGAIN_MS : HOP_MS);
      }
      var rb = t.closest('.ck-rb');
      if (rb) {
        var w = Number(rb.dataset.want);
        return steer(rb.dataset.steer, (choices[rb.dataset.steer] || 0) === w ? 0 : w);
      }
      var chip = t.closest('[data-wrong]');
      if (chip) {
        var on = chip.getAttribute('aria-pressed') !== 'true';
        chip.setAttribute('aria-pressed', on ? 'true' : 'false');
        wrong = wrong.filter(function (x) { return x !== chip.dataset.wrong; });
        if (on) wrong.push(chip.dataset.wrong);
        visit.draft = null;
        return say((on ? 'Marked as wrong: ' : 'Unmarked: ') + chip.dataset.wrong);
      }
      var eg = t.closest('.ck-tell__eg');
      if (eg) {
        var box = n.querySelector('.ck-tell textarea');
        box.value = visit.draft = eg.textContent;
        grow(box);
        drawTell();
        box.focus();
      }
    });
    n.addEventListener('input', function (e) {
      var box = e.target;
      if (box.closest('.ck-tell')) {
        visit.draft = box.value;
        if (visit.problem === 'no_answer') visit.problem = null;
        grow(box);
        drawTell();
      } else if (box.closest('.ck-note')) {
        visit.draft = box.value;
        n.querySelector('.ck-note__said').textContent = '';
        drawNote();
      }
    });
    n.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.target.closest('.ck-tell textarea')) {
        e.preventDefault();
        send(e.target.closest('form'));
      }
    });
    n.addEventListener('submit', function (e) {
      e.preventDefault();
      if (e.target.classList.contains('ck-tell')) send(e.target);
      else if (e.target.classList.contains('ck-note')) saveNote(e.target);
    });
  }

  /* ── When it opens by itself ── */

  function onTaste() {
    var view = document.querySelector('[data-view="profile/taste"].is-on');
    return !!view && !view.closest('[hidden]') && (!window.MM.you || MM.you.shown('profile'));
  }

  function maybeOpen() {
    var p = data && data.portrait;
    if (dlg || !p || p.made_at === data.seen_made_at || asked === p.made_at || !onTaste()) return;
    if (document.querySelector('dialog[open]')) return;
    asked = p.made_at;
    open();
  }

  /* Kept, never opened on: one that lands while the person is on the page is the page's to show,
     and the check-in opens by itself only as they arrive. */
  document.addEventListener('mm:taste-portrait', function (e) {
    if (!e.detail) return;
    var was = data;
    data = e.detail;
    if (was && was.seen_made_at && !data.seen_made_at) data.seen_made_at = was.seen_made_at;
    if (!dlg) return;
    // The rewrite this visit started landed, or ended without a new portrait.
    if (visit.updating && !data.updating) {
      visit.updating = false;
      visit.landed = !!data.portrait && data.portrait.made_at !== visit.madeAt;
    }
    if (typeof data.left === 'number' && !visit.busy) { visit.left = data.left; drawTell(); }
    drawSum();
  });

  document.addEventListener('mm:you-shown', function (e) {
    if (!e.detail || e.detail.view !== 'profile/taste') return;
    if (data) maybeOpen();
    else load().then(maybeOpen);
  });

  if (onTaste()) load().then(maybeOpen);

  window.MMTasteCheckin = { open: open };
})();
