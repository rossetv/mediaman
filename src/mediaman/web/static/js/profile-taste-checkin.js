/** What you like: the check-in, a dialog over Watch. Its first card is how mediaman sees the person:
 *  the summary, their styles, what tends to miss and their own words; Refresh taste walks on through
 *  each style (Less, About right or More), the styles offered beside them, what misses, a word in
 *  their own words, and what the visit changed. Someone mediaman has no portrait of gets a few cards
 *  to get to know them instead: what they put on, titles they loved, what to skip, and a note; so
 *  does someone whose portrait came from too few plays for picks, when the invitation brought them,
 *  as their answers are what their first picks are made from.
 *  Opened through MMTasteCheckin.open({from, at}); watch/you.js loads it on demand. Once closed, the
 *  portrait it showed counts as seen, on every device. Requires: core/api.js (MM.api), core/dom.js
 *  (MM.dom); modal-a11y.js (MM.inertPage), ui-feedback.js (UIFeedback), watch/you.js (MM.you) and
 *  watch/ask.js (MMWatch.ask), where loaded.
 *
 *   GET  /api/account/taste/portrait  → {available, filling, portrait: null | {made_at, made, made_by,
 *                                        summary, lanes:[{key, name, share, loves, was_share, new,
 *                                        choice, taken, anchors:[{title, poster}]}], offers:[…], avoid,
 *                                        stretch:{note}}, updating, updating_by, held, seen_made_at,
 *                                        note, left, enough_plays}; asked at each opening, and again while a
 *                                        rewrite runs or posters are looked up
 *   GET  /api/account/taste/know      → {kinds, titles:[{ref, title, poster}], plays, available}
 *   POST /api/account/taste/answers   {kinds, nope, loved, note} → {answered, picks, held: null |
 *                                        {reason: 'disabled'|'off'|'wait'|'daily_limit', until}}
 *   PUT  /api/account/taste/styles/K  {choice: -1|0|1}
 *   POST /api/account/taste/rewrite   → {updating, updating_by, held}: on leaving with a style
 *                                        changed, the portrait is rewritten from it, once
 *   POST /api/account/taste/chat      {message} → {status, reply, note, choices, left, updating, held}
 *   PUT  /api/account/taste/note      {note} → {note, updating, held}
 *   PUT  /api/account/taste/seen      {made_at}
 *   PUT  /api/account/taste/invite    {did: 'opened'}: it opened by itself, which it does once only;
 *                                     {did: 'later'}: Not now, which puts the invitation aside; on
 *                                     the check-in that opened by itself Not now sends nothing, and
 *                                     the invitation stays in Recommended
 *
 *  Each change saved dispatches mm:taste-changed on document; closing it dispatches mm:taste-seen.
 */
(function () {
  'use strict';

  if (window.MMTasteCheckin || !window.MM || !MM.api || !MM.dom) return;

  var URL_ = '/api/account/taste';
  var HOP_MS = 520;      // an answer is seen lit this long before the next card comes
  var HOP_AGAIN_MS = 260;
  var OUT_MS = 200;      // the dialog's fade, as --dur
  var POLL_MS = 4000;
  var QUICK_POLLS = 45;  // three minutes; a rewrite takes one or two
  var SLOW_POLL_MS = 20000;
  var FILL_MS = 60000;   // a poster lookup's twenty seconds, and a slow TMDB's last answer after them
  var LEAD_WORDS = 16;   // a first sentence longer than this is no heading
  var SAY_MAX = 500;
  var NOTE_MAX = 600;
  var EXAMPLES = ['More stories set at sea', 'I’ve gone off sitcoms lately', 'Less superhero stuff, more heists'];
  var SHADES = [100, 70, 52, 40, 30, 22];
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  var data = null;       // the latest portrait, as the API gave it
  var know = null;       // what the cards that get to know the person offer
  var deck = null;       // 'portrait', 'know' or 'writing'
  var opening = false;
  var dlg = null;
  var steps = [];
  var at = 0;
  var hop = null;
  var opener = null;
  var from = null;       // how the open check-in came: 'auto', 'invite', 'link' or 'button'
  var wrong = [];
  var before = {};       // style key → its choice as the check-in opened
  var choices = {};      // style key → its choice now
  var sent = {};         // style key → its choice as the server last took it
  var taken = {};        // style key → whether the portrait was made from its choice
  var queue = {};
  var names = {};
  var visit = null;
  var walk = null;       // the portrait the open check-in walks through
  var answers = null;    // {kinds, loved, nope, note, saved: null | {answered, picks, held}}
  var polls = 0;
  var pollTimer = null;
  var fillSince = 0;

  /* ── Helpers ── */

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function ico(name) { return MM.dom.icon(name).outerHTML; }
  function changed(detail) { document.dispatchEvent(new CustomEvent('mm:taste-changed', { detail: detail || null })); }
  function say(text) {
    var live = dlg && dlg.querySelector('[data-ck-live]');
    if (!live) return;
    live.textContent = '';
    setTimeout(function () { live.textContent = text; }, 30);
  }
  function toast(text, variant) { if (window.UIFeedback) UIFeedback.toast(text, { variant: variant || 'error' }); }
  function wordCount(s) { return String(s || '').split(/\s+/).filter(Boolean).length; }

  /* Send a change with whose page this is: the server refuses it for another. */
  function write(method, path, body) {
    var ask = window.MMWatch && window.MMWatch.ask;
    var known = !ask ? Promise.resolve() : ask.state() ? Promise.resolve() : ask.load().catch(function () {});
    return known.then(function () {
      var who = ask && ask.state() && ask.state().account;
      return MM.api[method](URL_ + path, body, who ? { headers: { 'X-Assist-Account': who } } : {});
    });
  }

  function clock(d) { return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }
  function when(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return '';
    var days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date(Date.now()).setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'today at ' + clock(d);
    if (days === 1) return 'tomorrow at ' + clock(d);
    return 'on ' + MM.dom.day(d) + ' at ' + clock(d);
  }

  function poster(a) {
    a = a || {};
    if (a.poster) return '<span class="ck-pp" title="' + esc(a.title) + '"><img src="' + esc(a.poster) + '" alt="" decoding="async" data-broken-on-error></span>';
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

  /* The summary's first sentence is the heading when it reads as one; else the whole is the text. */
  function split(summary) {
    var s = String(summary || ''), cut = s.indexOf('. ');
    var parts = cut < 0 ? [s, ''] : [s.slice(0, cut + 1), s.slice(cut + 2)];
    return wordCount(parts[0]) > LEAD_WORDS ? ['This is how mediaman sees you.', s] : parts;
  }

  /* The styles a rewrite by a scan moved, while the person has not looked it over. */
  function movedLanes(p) {
    if (!p || p.made_by === 'person' || p.made_at === data.seen_made_at) return [];
    return (p.lanes || []).filter(function (l) { return l.new || (l.was_share != null && l.share && l.was_share !== l.share); });
  }

  /* ── The cards ── */

  function plan() {
    if (deck === 'writing') return [{ kind: 'writing' }];
    if (deck === 'know') {
      var list = [{ kind: 'kcover' }, { kind: 'kinds' }];
      if (know.titles.length >= 4) list.push({ kind: 'titles' });
      list.push({ kind: 'nope' }, { kind: 'ksay' }, { kind: 'kdone' });
      return list;
    }
    var p = walk, cards = [{ kind: 'overview' }];
    (p.lanes || []).forEach(function (l) { cards.push({ kind: 'lane', lane: l }); });
    if ((p.offers || []).length) cards.push({ kind: 'offers' });
    if ((p.avoid || []).length) cards.push({ kind: 'avoid' });
    cards.push({ kind: 'say' }, { kind: 'done' });
    return cards;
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
    if (c) bits.push('<i>' + (c > 0 ? 'You’d try it' : 'Not for you') + (takenIn(o.key) ? ' · in your taste' : '') + '</i>');
    return bits.join(' · ');
  }

  function rowHTML(o) {
    return '<li class="ck-row" data-style="' + esc(o.key) + '" data-choice="0"><span class="ck-row__pics" aria-hidden="true">' +
      anchorsOf(o).slice(0, 2).map(poster).join('') + '</span><span class="ck-row__text"><b>' + esc(o.name) + '</b><small data-sub="' + esc(o.key) + '">' + offerSub(o) + '</small></span>' +
      '<span class="ck-row__steer" role="group" aria-label="' + esc(o.name) + '">' +
      '<button type="button" class="ck-rb" data-steer="' + esc(o.key) + '" data-want="-1" aria-pressed="false" aria-label="Not for me: ' + esc(o.name) + '">' + ico('i-minus') + '</button>' +
      '<button type="button" class="ck-rb" data-steer="' + esc(o.key) + '" data-want="1" aria-pressed="false" aria-label="I’d try ' + esc(o.name) + '">' + ico('i-plus') + '</button></span></li>';
  }

  /* Why no picks come from the answers now, and when they may. */
  function heldPicks(held) {
    if (held.reason === 'disabled' || held.reason === 'off') return 'New picks are switched off for now, so none are made from them yet.';
    var at = held.until ? when(held.until) : '';
    return at ? 'New picks can be made for you ' + at + ', so none are made from them yet.'
      : 'New picks can’t be made for you right now, so none are made from them yet.';
  }

  /* A choice the portrait was made from, as it stands: not one changed since the check-in opened. */
  function takenIn(key) {
    var c = choices[key] || 0;
    return !!c && c === (before[key] || 0) && !!taken[key];
  }
  function saidOf(key) {
    var c = choices[key] || 0;
    return c ? ico(c > 0 ? 'i-plus' : 'i-minus') + '<span>' + (c > 0 ? 'You asked for more' : 'You asked for less') +
      (takenIn(key) ? '\u00a0<span class="ck-tile__in">· in your taste</span>' : '') + '</span>' : '';
  }

  /* What stands in the way of a check-in now, said on the first card. */
  function lineHTML() {
    var w;
    if (data.updating) {
      w = ['i-sparkles', data.updating_by === 'scan' ? 'mediaman is rewriting your portrait from what you played.' : 'Rewriting your portrait from what you said.',
        polls > QUICK_POLLS ? 'This is taking longer than usual; it shows here once it is ready.' : 'About a minute. Refresh your taste once the new one is here.', ' is-working'];
    } else if (!data.available) {
      w = ['i-circle-info', 'The AI is off for now.', 'More and Less still count, and your words are saved as a note.', ''];
    } else if (data.left <= 0) {
      w = ['i-circle-info', 'No answers left today.', 'More and Less still count, and what you type is kept for tomorrow.', ''];
    } else if (data.held) {
      w = ['i-clock', 'Your portrait updates later.', heldWords(data.held), ' is-held'];
    } else {
      return '';
    }
    return '<p class="ck-upd ck-ov__line' + w[3] + '" role="status" data-ck-line><span class="ck-orb">' + ico(w[0]) + '</span><span><b>' + esc(w[1]) + '</b> ' + esc(w[2]) + '</span></p>';
  }

  function overviewHTML() {
    var p = walk, lanes = p.lanes || [], words = split(p.summary), moved = movedLanes(p);
    var h = '<div class="ck-words ck-ov"><p class="ck-kick">' + (moved.length ? 'Your taste moved' : 'How mediaman sees you') + '</p>' +
      '<h2 class="ck-title" id="ck-title">' + esc(words[0]) + '</h2>' +
      (words[1] ? '<p class="ck-text ck-ov__sum is-clamped" id="ck-ov-sum">' + esc(words[1]) + '</p><button type="button" class="ck-ov__more" data-ck-more aria-expanded="false" aria-controls="ck-ov-sum" hidden>Read all</button>' : '');
    if (moved.length) {
      h += '<div class="ck-ov__moved" aria-label="What moved">' + moved.map(function (l) {
        var up = l.new || l.share > l.was_share;
        return '<span class="ck-got ' + (up ? 'ck-got--more' : 'ck-got--fell') + '">' + ico(up ? 'i-arrow-up' : 'i-arrow-down') + '<b>' + (l.new ? 'New' : l.was_share + '% → ' + l.share + '%') + '</b><span>' + esc(l.name) + '</span></span>';
      }).join('') + '</div>';
    }
    h += lineHTML();
    var off = data.updating ? ' disabled' : '';
    if (lanes.length) {
      h += '<section class="ck-ov__styles" aria-labelledby="ck-ov-styles"><div class="ck-ov__head"><h3 class="ck-ov__h" id="ck-ov-styles">Your styles</h3><p class="ck-ov__sub">' + (data.updating ? 'Styles open for a check-in once the new portrait is here.' : 'Press one to check in on it.') + '</p></div>' +
        '<div class="ck-ov__bar" aria-hidden="true">' + lanes.map(function (l, i) {
          return '<span style="flex: ' + Math.max(1, l.share || 1) + ' 1 0; opacity: ' + (SHADES[i] || 20) / 100 + '"></span>';
        }).join('') + '</div><ul class="ck-ov__grid">' + lanes.map(function (l, i) {
          var c = choices[l.key] || 0;
          return '<li><button type="button" class="ck-tile" data-go="' + esc(l.key) + '" data-style="' + esc(l.key) + '" data-choice="' + c + '"' + off +
            ' aria-label="' + esc(l.name) + (l.share ? ', about ' + l.share + '% of what you watch' : '') + '. Check in on it">' +
            '<span class="ck-tile__pics" aria-hidden="true">' + anchorsOf(l).slice(0, 3).map(poster).join('') + '</span>' +
            '<span class="ck-tile__text"><span class="ck-tile__share"><i style="opacity: ' + (SHADES[i] || 20) / 100 + '"></i>' + (l.share ? l.share + '%' : 'A little') + '</span>' +
            '<b class="ck-tile__name">' + esc(l.name) + '</b>' + (l.loves ? '<span class="ck-tile__loves">' + esc(l.loves) + '</span>' : '') +
            '<span class="ck-tile__said" data-said="' + esc(l.key) + '">' + saidOf(l.key) + '</span></span></button></li>';
        }).join('') + '</ul></section>';
    }
    h += '<dl class="ck-ov__rows">';
    if ((p.avoid || []).length) {
      h += '<div class="ck-ov__row"><dt>Tends to miss with you</dt><dd>' + p.avoid.map(esc).join(' · ') + '</dd><dd class="ck-ov__act"><button type="button" class="ck-ov__link" data-go="avoid"' + off + '>Not right?</button></dd></div>';
    }
    h += '<div class="ck-ov__row"><dt>In your words</dt><dd' + (data.note ? '' : ' class="is-none"') + '>' + esc(data.note || 'Nothing yet.') + '</dd>' +
      '<dd class="ck-ov__act"><button type="button" class="ck-ov__link" data-go="say"' + off + '>' + (data.note ? 'Change' : 'Add something') + '</button></dd></div></dl>' +
      '<p class="ck-ov__foot">' + ico('i-lock') + '<span>Only you can see this, an admin included' + (p.made ? '. Updated ' + esc(p.made) : '') + '.</span></p></div>';
    return h;
  }

  function knowCount(kind) {
    var cards = steps.filter(function (s) { return /^(kinds|titles|nope|ksay)$/.test(s.kind); });
    for (var i = 0; i < cards.length; i++) if (cards[i].kind === kind) return 'Card ' + (i + 1) + ' of ' + cards.length;
    return '';
  }
  function knowArt(i) {
    var t = know.titles[i % Math.max(1, know.titles.length)];
    return t && t.poster ? t : null;
  }

  function knowHTML(s) {
    if (s.kind === 'kcover') {
      var fan = know.titles.slice(0, 3);
      return {
        cls: fan.length ? 'is-cover' : 'is-cover is-plain', art: knowArt(0),
        html: (fan.length ? '<div class="ck-art" aria-hidden="true">' + fan.map(poster).join('') + '</div>' : '') +
          '<div class="ck-words"><p class="ck-kick">Get to know you · about a minute</p><h2 class="ck-title" id="ck-title">What do you like to watch?</h2>' +
          '<p class="ck-text">' + (know.plays ? 'mediaman has seen a little of what you play, not enough to know your taste yet.' : 'mediaman doesn’t know your taste yet.') +
          ' A few quick cards, and your picks start from what you say.</p><p class="ck-ask">Only you see your answers. Change them any time in What you like.</p></div>'
      };
    }
    if (s.kind === 'kinds' || s.kind === 'nope') {
      var nope = s.kind === 'nope', set = nope ? answers.nope : answers.kinds;
      return {
        cls: 'is-plain', art: knowArt(nope ? 2 : 1),
        html: '<div class="ck-words"><p class="ck-kick">' + knowCount(s.kind) + '</p><h2 class="ck-title" id="ck-title">' + (nope ? 'Anything you’d rather skip?' : 'What do you put on?') + '</h2>' +
          '<p class="ck-text">' + (nope ? 'Press any mediaman should keep away from your picks.' : 'Press as many as you like.') + '</p>' +
          '<div class="ck-chips" role="group" aria-label="' + (nope ? 'What to skip' : 'What you put on') + '">' + know.kinds.map(function (k) {
            var dis = nope && answers.kinds.indexOf(k) >= 0;
            return '<button type="button" class="ck-chip' + (nope ? ' ck-chip--nope' : '') + '" data-know="' + (nope ? 'nope' : 'kinds') + '" data-v="' + esc(k) + '" aria-pressed="' + (set.indexOf(k) >= 0) + '"' +
              (dis ? ' disabled title="You put this on"' : '') + '>' + (nope ? '<s>' + esc(k) + '</s>' : esc(k)) + '</button>';
          }).join('') + '</div></div>'
      };
    }
    if (s.kind === 'titles') {
      return {
        cls: 'is-plain', art: knowArt(3),
        html: '<div class="ck-words"><p class="ck-kick">' + knowCount('titles') + '</p><h2 class="ck-title" id="ck-title">Any of these you loved?</h2>' +
          '<p class="ck-text">From the library. Press the ones you loved, wherever you watched them.</p>' +
          '<ul class="ck-loved" role="group" aria-label="Titles you loved">' + know.titles.map(function (t) {
            return '<li><button type="button" class="ck-loved__b" data-loved="' + esc(t.ref) + '" aria-pressed="' + (answers.loved.indexOf(t.ref) >= 0) + '">' + poster(t).replace('class="ck-pp"', 'class="ck-pp" aria-hidden="true"') +
              '<span class="ck-loved__tick" aria-hidden="true">' + ico('i-check') + '</span><span class="sr-only">' + esc(t.title) + '</span></button></li>';
          }).join('') + '</ul></div>'
      };
    }
    if (s.kind === 'ksay') {
      return {
        cls: 'is-plain', art: knowArt(4),
        html: '<div class="ck-words"><p class="ck-kick">' + knowCount('ksay') + '</p><h2 class="ck-title" id="ck-title">Anything else mediaman should know?</h2>' +
          '<p class="ck-text">What you are in the mood for, or anything you have gone off. You can leave it empty.</p>' +
          '<div class="ck-say"><form class="ck-note ck-note--know" novalidate><label class="ck-note__label" for="ck-note-in">In your words</label>' +
          '<textarea class="ck-note__in inp" id="ck-note-in" rows="4" maxlength="' + NOTE_MAX + '" placeholder="For example: I’ve gone off horror, and I love anything set at sea."></textarea>' +
          '<div class="ck-note__foot"><span class="ck-note__count"></span></div></form></div></div>'
      };
    }
    // kdone
    var got = answers.kinds.length + answers.loved.length + answers.nope.length + (answers.note ? 1 : 0);
    var title = function (ref) { var t = know.titles.filter(function (x) { return x.ref === ref; })[0]; return t ? t.title : ''; };
    var sum = got ? '<div class="ck-sum">' +
      answers.kinds.map(function (k) { return '<span class="ck-got ck-got--more">' + ico('i-plus') + '<span>' + esc(k) + '</span></span>'; }).join('') +
      answers.loved.map(function (r) { return '<span class="ck-got ck-got--more">' + ico('i-check') + '<span>' + esc(title(r)) + '</span></span>'; }).join('') +
      answers.nope.map(function (k) { return '<span class="ck-got ck-got--less">' + ico('i-minus') + '<span>' + esc(k) + '</span></span>'; }).join('') +
      (answers.note ? '<span class="ck-got ck-got--note">' + ico('i-pencil') + '<span>Kept in your words</span></span>' : '') + '</div>' : '';
    var saved = answers.saved || {}, held = saved.held;
    var status = !got ? '' : saved.picks
      ? '<p class="ck-upd is-working" role="status"><span class="ck-orb">' + ico('i-sparkles') + '</span><span><b>Making your picks.</b> A minute or two. They land in Recommended on Watch.</span></p>'
      : held ? '<p class="ck-upd is-held" role="status"><span class="ck-orb">' + ico('i-clock') + '</span><span><b>Your answers are kept.</b> ' + esc(heldPicks(held)) + '</span></p>'
        : '<p class="ck-text">Your picks use what you said from now.</p>';
    return {
      cls: 'is-plain', art: knowArt(5),
      html: '<div class="ck-words"><p class="ck-kick">Done</p><h2 class="ck-title" id="ck-title">' + (got ? 'Thanks. That’s a start.' : 'Nothing to go on yet.') + '</h2>' +
        (got ? sum + status : '<p class="ck-text">You pressed nothing, so mediaman will learn from what you play instead. You can do this any time from What you like.</p>') + '</div>'
    };
  }

  function stepHTML(s) {
    if (s.kind === 'writing') {
      return {
        cls: 'is-plain',
        html: '<div class="ck-words"><p class="ck-kick">What you like</p><h2 class="ck-title" id="ck-title">Writing your first portrait</h2>' +
          '<p class="ck-text">mediaman is reading what you have played and what you told it. About a minute. You can close this: it will be here when you come back.</p>' +
          '<p class="ck-upd is-working" role="status"><span class="ck-orb">' + ico('i-sparkles') + '</span><span><b>Writing.</b> This card turns into your portrait once it is ready.</span></p></div>'
      };
    }
    if (deck === 'know') return knowHTML(s);
    var p = walk, lanes = p.lanes || [];
    if (s.kind === 'overview') return { cls: 'is-plain is-overview', art: withArt(lanes), html: overviewHTML() };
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
          }).join('') + '</div><p class="ck-taken" data-taken="' + esc(l.key) + '"' + (takenIn(l.key) ? '' : ' hidden') + '>' + ico('i-check') +
          '<span>Taken into your taste</span></p></div>'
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
      if (typeof r.left === 'number') visit.left = data.left = r.left;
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
    var save = form.querySelector('button[type="submit"]');
    if (save) save.disabled = form.classList.contains('is-saving') || box.value.trim() === (data.note || '');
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
    if (r.updating) {
      visit.updating = true; visit.held = null; data.updating = true; data.updating_by = 'person';
      // The rewrite reads every choice sent by now: only one changed after it needs another.
      visit.base = Object.assign({}, sent);
      follow();
    }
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
    if (visit.landed) line = ['i-check', 'Your portrait was rewritten from what you said', 'It is on the first card now.', ''];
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
    var styled = chips.length;
    if (visit.note) chips.push('<span class="ck-got ck-got--note">' + ico('i-pencil') + '<span>Kept in your words</span></span>');
    return (chips.length
      ? '<p class="ck-text">This visit you asked for:</p><div class="ck-sum">' + chips.join('') + '</div><p class="ck-text">' +
        (styled && data.available ? 'It counts in your picks and searches from now, and when you close this, mediaman rewrites your portrait from it.'
          : 'It counts from your next picks and your next search. Nothing to wait for.') + '</p>'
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
    Array.prototype.forEach.call(dlg.querySelectorAll('[data-said]'), function (n) { n.innerHTML = saidOf(n.dataset.said); });
    Array.prototype.forEach.call(dlg.querySelectorAll('[data-taken]'), function (n) { n.hidden = !takenIn(n.dataset.taken); });
    var offers = (walk && walk.offers) || [];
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

  /* ── Getting to know someone ── */

  function finishKnow() {
    var box = dlg.querySelector('.ck-note textarea');
    answers.note = box ? box.value.replace(/\s+/g, ' ').trim().slice(0, NOTE_MAX) : answers.note;
    var got = answers.kinds.length + answers.loved.length + answers.nope.length + (answers.note ? 1 : 0);
    if (!got) { show(at + 1); return; }
    var next = dlg.querySelector('[data-ck-next]');
    next.disabled = true;
    next.textContent = 'Saving';
    var mine = dlg;
    write('post', '/answers', { kinds: answers.kinds, nope: answers.nope, loved: answers.loved, note: answers.note }).then(function (r) {
      answers.saved = { answered: !!r.answered, picks: !!r.picks, held: r.held || null };
      changed({ answered: answers.saved.answered, picks: answers.saved.picks, held: answers.saved.held });
      if (dlg === mine) show(at + 1);
    }, function (err) {
      toast(MM.api.messageOf(err, 'Couldn’t save your answers. Try again in a moment.'));
      if (dlg === mine) { next.disabled = false; next.textContent = 'Finish'; }
    });
  }

  /* ── The dialog ── */

  /* A card taller than its sheet fades at its foot until its end is reached. */
  function long() {
    var n = dlg && dlg.querySelector('.ck-step');
    if (!n) return;
    n.classList.toggle('is-long', n.scrollHeight > n.clientHeight + 2);
    n.classList.toggle('is-end', n.scrollTop + n.clientHeight >= n.scrollHeight - 2);
  }

  /* The summary is cut to a few lines, with Read all, only where it runs longer. */
  function clampSum() {
    var sum = dlg && dlg.querySelector('.ck-ov__sum'), more = dlg && dlg.querySelector('[data-ck-more]');
    if (!sum || !more || more.getAttribute('aria-expanded') === 'true') return;
    more.hidden = sum.scrollHeight <= sum.clientHeight + 2;
  }

  function footer(s) {
    var back_ = dlg.querySelector('[data-ck-back]'), next = dlg.querySelector('[data-ck-next]'), alt = dlg.querySelector('[data-ck-alt]'), hint = dlg.querySelector('.ck__hint');
    var first = at === 0, last = at === steps.length - 1;
    back_.hidden = first || s.kind === 'kdone';
    alt.hidden = !(s.kind === 'kcover' || s.kind === 'done' || s.kind === 'kdone' && answers.saved && answers.saved.picks);
    alt.textContent = s.kind === 'kcover' ? 'Not now' : 'See your picks';
    next.disabled = s.kind === 'overview' && !!data.updating;
    next.textContent = s.kind === 'overview' ? 'Refresh taste' : s.kind === 'kcover' ? 'Start' : s.kind === 'writing' ? 'Close'
      : last ? 'Done' : s.kind === 'say' || s.kind === 'ksay' ? 'Finish' : 'Next';
    next.className = 'btn btn--lg ' + (s.kind === 'lane' ? 'watch-btn--grey' : 'watch-btn--play');
    var cards = steps.length - 2;
    hint.textContent = s.kind === 'lane' ? 'Card ' + at + ' of ' + cards : '';
  }

  function show(n, back) {
    clearTimeout(hop);
    at = Math.max(0, Math.min(steps.length - 1, n));
    var s = steps[at], d = stepHTML(s), stage = dlg.querySelector('.ck__stage');
    stage.innerHTML = '<section class="ck-step ' + (d.cls || '') + (back ? ' is-back' : '') + '"' + (d.key ? ' data-style="' + esc(d.key) + '" data-choice="0"' : '') +
      ' aria-labelledby="ck-title" tabindex="-1">' + d.html + '</section>';
    var step = stage.firstElementChild;
    MM.dom.placed(step, 'mine');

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

    // The bar counts the cards between the first and the last: none lit on the first, all on the last.
    var cards = steps.length - 2;
    Array.prototype.forEach.call(dlg.querySelectorAll('.ck__prog > i'), function (i, k) { i.className = k + 1 < at ? 'is-done' : k + 1 === at ? 'is-on' : ''; });
    dlg.querySelector('.ck__prog').setAttribute('aria-valuenow', Math.max(0, Math.min(at, cards)));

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
      if (deck === 'know') nbox.value = answers.note;
      else nbox.value = visit.draft != null ? visit.draft : (data.note || '') + (extra && (data.note || '').indexOf(extra) < 0 ? ((data.note ? ' ' : '') + extra) : '');
      drawNote();
    }
    sync();
    footer(s);
    clampSum();
    long();
    step.addEventListener('scroll', long, { passive: true });
    step.focus({ preventScroll: true });
    var title = stage.querySelector('#ck-title');
    var lanes = steps.filter(function (x) { return x.kind === 'lane'; }).length;
    say((s.kind === 'lane' ? 'Style ' + at + ' of ' + lanes + ': ' : '') + (title ? title.textContent : ''));
  }

  /* The few cards, not the portrait: for someone with none, and for someone whose portrait came
     from too few plays for picks when the invitation brought them, since picks follow only answers. */
  function knowing(d, how) {
    return !d.portrait ? !d.updating : d.enough_plays === false && (how === 'invite' || how === 'auto');
  }

  function fresh() {
    var p = walk = knowing(data, from) ? null : data.portrait;
    before = {}; choices = {}; sent = {}; queue = {}; names = {}; taken = {}; wrong = [];
    if (p) {
      (p.lanes || []).concat(p.offers || []).forEach(function (s) { names[s.key] = s.name; before[s.key] = s.choice || 0; taken[s.key] = !!s.taken; });
      Object.keys(before).forEach(function (k) { choices[k] = sent[k] = before[k]; });
    }
    visit = { left: typeof data.left === 'number' ? data.left : 0, busy: false, problem: null, said: null, draft: null, note: false, updating: false, held: null, landed: false, madeAt: p && p.made_at, base: Object.assign({}, before) };
    answers = { kinds: [], loved: [], nope: [], note: '', saved: null };
    deck = p ? 'portrait' : knowing(data, from) ? 'know' : 'writing';
    steps = plan();
  }

  /* The cards drawn again for what the server says now, as when a first portrait lands. */
  function redeck(to) {
    var cards = steps.length;
    fresh();
    if (steps.length !== cards) drawProg();
    show(to || 0);
  }

  function drawProg() {
    var prog = dlg.querySelector('.ck__prog');
    prog.innerHTML = steps.slice(2).map(function () { return '<i></i>'; }).join('');
    prog.setAttribute('aria-valuemax', String(Math.max(0, steps.length - 2)));
  }

  function startAt(to) {
    if (!to) return 0;
    for (var i = 0; i < steps.length; i++) {
      var s = steps[i];
      if ((s.kind === 'lane' && s.lane.key === to) || s.kind === to) return i;
    }
    return 0;
  }

  function build(opts) {
    fresh();
    opener = opts.opener || document.activeElement;
    // Safari gives a pressed button no focus, and a check-in that opened by itself had no trigger:
    // the keyboard then goes back to Recommended's What you like, or the profile button.
    if (!opener || opener === document.body || !opener.matches('button, a[href], input, select, textarea, summary')) opener = null;

    dlg = document.createElement('dialog');
    dlg.className = 'ck';
    dlg.setAttribute('aria-label', deck === 'know' ? 'Get to know you' : 'What you like');
    dlg.innerHTML = '<div class="ck__veil" data-ck-close></div><div class="ck__card"><div class="ck__bg" aria-hidden="true"></div>' +
      '<header class="ck__top"><div class="ck__prog" role="progressbar" aria-label="Check-in progress" aria-valuemin="0"></div>' +
      '<button type="button" class="ck__x" data-ck-close aria-label="Close">' + ico('i-xmark') + '</button></header><div class="ck__stage"></div>' +
      '<footer class="ck__foot"><button type="button" class="btn btn--lg btn--ghost" data-ck-back>Back</button><span class="ck__hint"></span><span class="ck__gap"></span>' +
      '<button type="button" class="btn btn--lg watch-btn--grey" data-ck-alt></button><button type="button" class="btn btn--lg watch-btn--play" data-ck-next></button></footer>' +
      '<p class="sr-only" aria-live="polite" data-ck-live></p></div>';
    drawProg();
    wire(dlg);
    document.body.appendChild(dlg);
    dlg.showModal();
    // The page behind stands still: WebKit would scroll it on Space and Page Down.
    dlg.letPageGo = MM.dom.holdPage();
    if (MM.inertPage) MM.inertPage.hold(dlg);
    show(deck === 'portrait' && !data.updating ? startAt(opts.at) : 0);
    var mine = dlg;
    if (calm.matches) mine.classList.add('is-open');
    else requestAnimationFrame(function () { requestAnimationFrame(function () { mine.classList.add('is-open'); }); });
    follow();
  }

  function load(how) {
    return MM.api.get(URL_ + '/portrait').then(function (d) {
      data = d;
      if (!knowing(d, how)) return d;
      return MM.api.get(URL_ + '/know').then(function (k) {
        know = { kinds: k.kinds || [], titles: k.titles || [], plays: k.plays || 0 };
        return d;
      });
    });
  }

  /* opts: {from: 'auto' | 'invite' | 'link' | 'button', at: a style's key, 'avoid' or 'say'}. */
  function open(opts) {
    opts = opts || {};
    if (dlg || opening) return Promise.resolve(false);
    opening = true;
    return load(opts.from || 'button').then(function () {
      opening = false;
      if (dlg) return false;
      // Not over what came up meanwhile, when nobody asked for it.
      if (opts.from === 'auto' && document.querySelector('dialog[open]')) return false;
      from = opts.from || 'button';
      build(opts);
      if (from === 'auto') write('put', '/invite', { did: 'opened' }).catch(function () {});
      return true;
    }, function (err) {
      opening = false;
      if (opts.from !== 'auto') toast(MM.api.messageOf(err, 'What you like didn’t load. Try again in a moment.'));
      return false;
    });
  }

  /* While a rewrite runs, the server is asked again every few seconds for three minutes, then now
     and then; while posters are looked up, every few seconds for a minute. */
  function follow() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (!dlg) return;
    if (data.updating) {
      fillSince = 0;
    } else if (data.filling) {
      if (!fillSince) fillSince = Date.now();
      if (Date.now() - fillSince >= FILL_MS) { fillSince = 0; return; }
    } else {
      fillSince = 0;
      polls = 0;
      return;
    }
    pollTimer = setTimeout(function () {
      polls += 1;
      MM.api.get(URL_ + '/portrait').then(take, function () {}).then(follow);
    }, data.updating && polls >= QUICK_POLLS ? SLOW_POLL_MS : POLL_MS);
  }

  function stopFollowing() {
    clearTimeout(pollTimer);
    pollTimer = null;
    polls = 0;
    fillSince = 0;
  }

  /* What the server says now: a portrait that landed is drawn on the first card; posters found are
     put on the cards that showed only a title. */
  function take(d) {
    if (!dlg || !d) return;
    var was = data;
    data = d;
    if (!data.seen_made_at && was.seen_made_at) data.seen_made_at = was.seen_made_at;
    var made = d.portrait && d.portrait.made_at, had = was.portrait && was.portrait.made_at;
    if (visit.updating && !d.updating) {
      visit.updating = false;
      visit.landed = !!made && made !== visit.madeAt;
    }
    if (typeof d.left === 'number' && !visit.busy) { visit.left = d.left; drawTell(); }
    var kind = steps[at].kind;
    if (made !== had && (kind === 'overview' || kind === 'writing')) { redeck(0); return; }
    if (made === had && made) {
      walk = d.portrait;
      steps.forEach(function (s) {
        if (s.kind === 'lane') s.lane = (walk.lanes || []).filter(function (l) { return l.key === s.lane.key; })[0] || s.lane;
      });
    }
    if (kind === 'overview' || kind === 'lane' || kind === 'offers') {
      var scroll = dlg.querySelector('.ck-step').scrollTop;
      show(at);
      dlg.querySelector('.ck-step').scrollTop = scroll;
    } else {
      drawSum();
    }
  }

  /* Closed any way, the portrait it showed counts as seen, here and on every device, and so does
     the one its own rewrite made while it was open. */
  function markSeen() {
    var p = visit && visit.landed && data && data.portrait ? data.portrait : walk;
    if (!p || !data || data.seen_made_at === p.made_at) return;
    data.seen_made_at = p.made_at;
    write('put', '/seen', { made_at: p.made_at }).catch(function () {});
  }

  /* Left with a style changed since the check-in opened, or since a rewrite it started, the
     portrait is rewritten from it: once, after every press has reached the server. */
  function rewriteOnLeave() {
    var mine = sent, base = visit.base, presses = Object.keys(queue).map(function (k) { return queue[k]; });
    Promise.all(presses).then(function () {
      var moved = Object.keys(mine).some(function (k) { return (mine[k] || 0) !== (base[k] || 0); });
      if (!moved) return;
      write('post', '/rewrite', {}).then(function (r) {
        if (r.updating) toast('Updating your taste from what you chose. It takes about a minute, and What you like shows it then.', 'info');
        else if (r.held) toast('Your portrait updates later. ' + heldWords(r.held) + ' What you chose counts from now.', 'info');
        changed();
      }, function (err) {
        toast(MM.api.messageOf(err, 'What you chose is kept, but your portrait couldn’t be rewritten just now.'));
      });
    });
  }

  function close(then) {
    if (!dlg) return;
    var n = dlg, how = from, k = steps[at] && steps[at].kind;
    dlg = null;
    clearTimeout(hop);
    stopFollowing();
    n.classList.remove('is-open');
    markSeen();
    // With no AI to ask, the choices count as they are and wait for the next portrait.
    if (walk && data.available) rewriteOnLeave();
    document.dispatchEvent(new CustomEvent('mm:taste-seen', { detail: { state: null } }));
    if (how === 'auto' && deck === 'know' && k !== 'kdone') toast('It won’t open by itself again. It waits here, in Recommended.', 'info');
    setTimeout(function () {
      if (n.open) n.close();
      n.remove();
      n.letPageGo();
      if (MM.inertPage) MM.inertPage.release(n);
      // Answers can put the picks being made, or where they stand, in the invitation's place.
      var rec = '[data-discover-row="recommended"]';
      var held = [opener, document.querySelector(rec + ' .rec-line__taste'), document.querySelector(rec + ' .rec-ci__start'),
        document.querySelector(rec + ':not([inert])'), document.querySelector('.profile-btn')].filter(function (b) {
        return b && b.isConnected && !b.closest('[inert]') && b.getClientRects().length;
      });
      // One the person can see, so that they stay where they were; the profile button always is.
      // A button partly on screen is seen; the section, far taller, only whole.
      var back = held.filter(function (b) {
        var r = b.getBoundingClientRect();
        return b.matches(rec) ? r.top >= 0 && r.bottom <= window.innerHeight : r.bottom > 0 && r.top < window.innerHeight;
      })[0] || held[0];
      if (back && back.matches(rec) && !back.hasAttribute('tabindex')) back.setAttribute('tabindex', '-1');
      if (back && typeof back.focus === 'function') back.focus({ preventScroll: true });
      if (then) then();
    }, calm.matches ? 0 : OUT_MS);
  }

  function radios(f, dir) {
    var group = Array.prototype.slice.call(f.parentNode.querySelectorAll('[role="radio"]'));
    var to = group[(group.indexOf(f) + dir + group.length) % group.length];
    to.focus();
  }

  function next() {
    var s = steps[at];
    if (s.kind === 'writing' || at === steps.length - 1) return close();
    if (s.kind === 'ksay') return finishKnow();
    show(at + 1);
  }

  function toggle(list, v) {
    var i = list.indexOf(v);
    if (i >= 0) list.splice(i, 1); else list.push(v);
    return i < 0;
  }

  function wire(n) {
    n.addEventListener('cancel', function (e) { e.preventDefault(); if (n === dlg) close(); });
    n.addEventListener('keydown', function (e) {
      if (n !== dlg || e.isComposing) return;
      if (e.key === 'Escape') { e.preventDefault(); close(); return; }
      if (e.target.closest('textarea, input')) return;
      var radio = e.target.closest('[role="radio"]');
      if (radio && /^Arrow/.test(e.key)) { e.preventDefault(); radios(radio, e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 1); return; }
      var s = steps[at].kind;
      if (e.key === 'ArrowRight' && at < steps.length - 1 && s !== 'ksay' && s !== 'writing' && !(s === 'overview' && data.updating)) { e.preventDefault(); show(at + 1); }
      else if (e.key === 'ArrowLeft' && at > 0 && s !== 'kdone') { e.preventDefault(); show(at - 1, true); }
    });
    n.addEventListener('click', function (e) {
      if (n !== dlg) return;
      var t = e.target;
      if (t.closest('[data-ck-close]')) return close();
      if (t.closest('[data-ck-back]')) return show(at - 1, true);
      if (t.closest('[data-ck-alt]')) {
        var picks = steps[at].kind !== 'kcover';
        // The invitation that brought the check-in goes for a while; one that opened by itself only
        // stops doing so, and the invitation stays in Recommended.
        if (!picks && from !== 'auto') write('put', '/invite', { did: 'later' }).catch(function () {});
        return close(picks && window.MM.you ? function () { MM.you.close(); } : null);
      }
      var nx = t.closest('[data-ck-next]');
      if (nx) return nx.disabled ? null : next();
      var more = t.closest('[data-ck-more]');
      if (more) {
        var sum = n.querySelector('.ck-ov__sum'), on = more.getAttribute('aria-expanded') !== 'true';
        sum.classList.toggle('is-clamped', !on);
        more.setAttribute('aria-expanded', String(on));
        more.textContent = on ? 'Show less' : 'Read all';
        return long();
      }
      var go = t.closest('[data-go]');
      if (go) return go.disabled ? null : show(startAt(go.dataset.go));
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
        var on2 = chip.getAttribute('aria-pressed') !== 'true';
        chip.setAttribute('aria-pressed', on2 ? 'true' : 'false');
        wrong = wrong.filter(function (x) { return x !== chip.dataset.wrong; });
        if (on2) wrong.push(chip.dataset.wrong);
        visit.draft = null;
        return say((on2 ? 'Marked as wrong: ' : 'Unmarked: ') + chip.dataset.wrong);
      }
      var kb = t.closest('[data-know]');
      if (kb && !kb.disabled) return kb.setAttribute('aria-pressed', String(toggle(answers[kb.dataset.know], kb.dataset.v)));
      var lb = t.closest('[data-loved]');
      if (lb) return lb.setAttribute('aria-pressed', String(toggle(answers.loved, lb.dataset.loved)));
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
        if (deck === 'know') answers.note = box.value;
        else { visit.draft = box.value; n.querySelector('.ck-note__said').textContent = ''; }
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
      else if (e.target.classList.contains('ck-note') && deck !== 'know') saveNote(e.target);
    });
  }

  window.addEventListener('resize', function () { if (dlg) { clampSum(); long(); } });

  window.MMTasteCheckin = { open: open, isOpen: function () { return !!dlg || opening; } };
})();
