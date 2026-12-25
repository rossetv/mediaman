/**
 * Pair a TV: the six numbers the TV shows, typed or from its QR code, then the TV's name.
 * A code from a QR code is only filled in; the person agrees to it.
 * Where the server says the TV is on another network, the number the TV shows is asked for too.
 *
 * Requires: core/api.js (MM.api), core/dom.js (MM.dom), ui-feedback.js (UIFeedback).
 */
(function () {
  'use strict';

  var LATER = 'Something went wrong. Try again.';
  var WHY = {
    wrong_code: 'That code isn’t right, or it has run out. Type the one on the TV now.',
    wrong_match: 'That wasn’t the number, so nothing was paired. The TV shows a new code: type it to try again.',
    ran_out: 'The code ran out, so nothing was paired. The TV shows a new one: type it to try again.',
    too_many_tries: 'Too many wrong codes. Wait five minutes, then use a new code.',
    too_many_tvs: 'You have as many TVs as you can. Unpair one in your Profile, then try again.',
  };

  var form = document.getElementById('pair-form');
  var ask = document.getElementById('pair-ask');
  var steps = document.getElementById('pair-steps');
  var boxes = document.getElementById('pair-boxes');
  var code = document.getElementById('pair-code');
  var why = document.getElementById('pair-why');
  var agree = document.getElementById('pair-agree');
  var naming = document.getElementById('pair-name-form');
  var name = document.getElementById('pair-name');
  var nameWhy = document.getElementById('pair-name-why');
  var save = document.getElementById('pair-save');
  var done = document.getElementById('pair-done');
  var hint = why.textContent;
  var pills = [].slice.call(naming.querySelectorAll('.fpill'));
  var busy = false;
  var tv = null;
  var others = [];
  var touched = false;
  var fromQr = false;
  var matching = document.getElementById('pair-match-form');
  var matchBoxes = document.getElementById('pair-match-boxes');
  var match = document.getElementById('pair-match');
  var matchWhy = document.getElementById('pair-match-why');
  var matchGo = document.getElementById('pair-match-go');
  var stopped = document.getElementById('pair-stopped');
  var farCode = '';
  var ranOut = null;
  // A link's code is being asked about; `asks` tells a late answer about an earlier link from this one's.
  var opening = false;
  var asks = 0;

  // Refused for a password the person must change first: the answer names that page.
  function sentAway(err) {
    if (!err || !err.data || err.data.redirect !== '/force-password-change') return false;
    location.href = err.data.redirect;
    return true;
  }

  function paint() {
    [].forEach.call(boxes.querySelectorAll('i'), function (box, n) {
      box.textContent = code.value.charAt(n);
      box.classList.toggle('at', n === code.value.length && !code.readOnly);
    });
  }

  // `again` is an answer to a press: it is cleared and then written, so a status that has the same
  // words as before is still read out. A hint is written only when its words change.
  function say(node, text, bad, again) {
    var cls = bad ? 'pair__why bad' : 'pair__why';
    clearTimeout(node.pending);
    if (again) {
      node.className = cls;
      node.textContent = '';
      node.pending = setTimeout(function () { node.textContent = text; }, 80);
      return;
    }
    if (node.className === cls && node.textContent === text) return;
    node.className = cls;
    node.textContent = text;
  }

  // `asked` is a code from a QR code, which waits for the person's yes.
  function show(asked) {
    fromQr = Boolean(asked);
    code.value = asked || '';
    code.readOnly = fromQr;
    ask.hidden = agree.hidden = !fromQr;
    steps.hidden = Boolean(asked);
    boxes.classList.remove('is-bad');
    say(why, hint);
    paint();
    (asked ? agree : code).focus({ preventScroll: true });
  }

  function refuse(text) {
    show('');
    boxes.classList.add('is-bad');
    say(why, text, true, true);
  }

  function setBusy(on) {
    busy = on;
    agree.setAttribute('aria-disabled', String(on));
    code.readOnly = on || fromQr;
    if (on) say(why, 'Pairing…');
    paint();
  }

  function paintMatch() {
    [].forEach.call(matchBoxes.querySelectorAll('i'), function (box, n) {
      box.textContent = match.value.charAt(n);
      box.classList.toggle('at', n === match.value.length && !match.readOnly);
    });
    matchGo.setAttribute('aria-disabled', String(busy || match.value.length < 2));
  }

  function setSending(on) {
    busy = match.readOnly = on;
    if (on) say(matchWhy, 'Pairing…');
    paintMatch();
  }

  function leaveMatch() {
    clearTimeout(ranOut);
    match.value = farCode = '';
    matching.hidden = true;
  }

  function back(text) {
    leaveMatch();
    form.hidden = false;
    refuse(text);
  }

  function askMatch(typed, seconds) {
    farCode = typed;
    form.hidden = true;
    matching.hidden = false;
    match.value = '';
    say(matchWhy, 'You have one try.');
    paintMatch();
    match.focus({ preventScroll: true });
    clearTimeout(ranOut);
    // Once the number is sent, the answer says what became of the code.
    ranOut = setTimeout(function () { if (!busy) back(WHY.ran_out); }, seconds * 1000);
  }

  function setOpening(on) {
    opening = on;
    if (on) agree.setAttribute('aria-disabled', 'true');
    else agree.removeAttribute('aria-disabled');
  }

  // A link's code: whether the number is needed is the server's to say, before the press.
  function open(asked) {
    var mine = ++asks;
    setOpening(true);
    MM.api.post('/api/tvs/pair/open', { code: asked }).then(function (data) {
      if (mine !== asks) return;
      setOpening(false);
      if (data.match_needed) askMatch(asked, data.expires_in_s);
    }, function (err) {
      if (mine !== asks || sentAway(err)) return;
      setOpening(false);
      var kind = err && err.error;
      if (WHY[kind]) refuse(WHY[kind]);
      // Not answered: the code stays, and pairing it checks again.
      else say(why, LATER, true, true);
    });
  }

  function pair() {
    if (busy || opening) return;
    var typed = code.value;
    setBusy(true);
    MM.api.post('/api/tvs/pair', { code: typed }).then(function (data) {
      setBusy(false);
      paired(data.tv);
    }, function (err) {
      if (sentAway(err)) return;
      setBusy(false);
      var kind = err && err.error;
      if (kind === 'match_needed') {
        askMatch(typed, err.data.expires_in_s);
      } else if (kind === 'wrong_code' || kind === 'too_many_tries' || kind === 'too_many_tvs') {
        refuse(WHY[kind]);
      } else {
        // The code may still be good: one press sends it again. A phone's number pad has no Go key,
        // so the button stays for a typed code too.
        show(fromQr ? typed : '');
        agree.hidden = false;
        code.value = typed;
        paint();
        say(why, MM.api.messageOf(err, LATER), true, true);
      }
    });
  }

  function mark() {
    pills.forEach(function (pill) {
      var on = pill.textContent.trim() === name.value.trim();
      pill.classList.toggle('on', on);
      pill.setAttribute('aria-pressed', String(on));
    });
  }

  function same(a, b) {
    // The server keeps a name with its runs of spaces made one.
    return a.split(/\s+/).join(' ').trim().toLowerCase() === b.split(/\s+/).join(' ').trim().toLowerCase();
  }

  function taken(wanted) {
    return others.some(function (other) { return same(other, wanted); });
  }

  function repeats() {
    say(nameWhy, taken(name.value) ? 'You already have a TV with this name. You can still use it.' : '');
  }

  function firstFree() {
    var pick = 'Living room';
    for (var n = 2; taken(pick); n++) pick = 'Living room ' + n;
    return pick;
  }

  function sayPeople(got) {
    var list = document.getElementById('pair-people');
    var people = Array.isArray(got.people) ? got.people : [];
    var faces = got.avatars || {};
    list.textContent = '';
    people.forEach(function (who) {
      var li = document.createElement('li');
      var face = MM.dom.avatar(who, faces[who]);
      var words = document.createElement('span');
      words.textContent = who;
      li.appendChild(face);
      li.appendChild(words);
      list.appendChild(li);
    });
    list.hidden = people.length < 2;
    var line = document.getElementById('pair-people-say');
    line.hidden = people.length < 2;
    line.textContent = 'Each of you can play here, and pause or stop whatever plays.';
  }

  function ready(got) {
    form.hidden = naming.hidden = true;
    done.hidden = false;
    sayPeople(got);
    document.getElementById('pair-ready-name').textContent = got.name + ' is ready';
    document.getElementById('pair-ready').focus({ preventScroll: true });
  }

  function paired(got) {
    // A TV others are paired with keeps the name they gave it: nothing to ask.
    if (Array.isArray(got.people) && got.people.length > 1) { tv = got; ready(got); return; }
    tv = got;
    others = [];
    touched = false;
    form.hidden = true;
    naming.hidden = false;
    // A TV paired again has its name.
    name.value = got.name === 'TV' ? 'Living room' : got.name;
    say(nameWhy, '');
    mark();
    document.getElementById('pair-ok').focus({ preventScroll: true });
    // The list only helps: whatever it does, the form stays as shown.
    MM.api.get('/api/tvs').then(function (data) {
      if (tv !== got || naming.hidden || !data || !Array.isArray(data.tvs)) return;
      others = data.tvs.filter(function (t) { return t && t.id !== got.id && typeof t.name === 'string'; })
        .map(function (t) { return t.name; });
      if (got.name === 'TV' && !touched) {
        name.value = firstFree();
        mark();
      }
      if (touched && !busy && nameWhy.className.indexOf('bad') < 0) repeats();
    }).catch(function () {});
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (code.value.length === 6) { pair(); return; }
    if (busy) return;
    // The button stays after a failed send, so it can be pressed with a code since shortened.
    boxes.classList.add('is-bad');
    say(why, 'The code needs six numbers.', true, true);
    code.focus({ preventScroll: true });
  });
  code.addEventListener('input', function () {
    if (busy) return;
    code.value = code.value.replace(/\D/g, '').slice(0, 6);
    boxes.classList.remove('is-bad');
    say(why, hint);
    paint();
    if (code.value.length === 6) pair();
  });

  match.addEventListener('input', function () {
    if (busy) return;
    match.value = match.value.replace(/\D/g, '').slice(0, 2);
    paintMatch();
  });
  matching.addEventListener('submit', function (e) {
    e.preventDefault();
    if (busy || match.value.length < 2) return;
    setSending(true);
    MM.api.post('/api/tvs/pair', { code: farCode, match: match.value }).then(function (data) {
      setSending(false);
      leaveMatch();
      paired(data.tv);
    }, function (err) {
      if (sentAway(err)) return;
      setSending(false);
      var kind = err && err.error;
      // A code gone at this step ran out, or the TV made another.
      back(kind === 'wrong_code' ? WHY.ran_out : WHY[kind] || MM.api.messageOf(err, LATER));
    });
  });
  document.getElementById('pair-stop').addEventListener('click', function () {
    if (busy) return;
    MM.api.post('/api/tvs/pair/stop', { code: farCode }).catch(sentAway);
    leaveMatch();
    stopped.hidden = false;
    document.getElementById('pair-stopped-ok').focus({ preventScroll: true });
  });

  pills.forEach(function (pill) {
    pill.addEventListener('click', function () {
      name.value = pill.textContent.trim();
      touched = true;
      repeats();
      mark();
    });
  });
  name.addEventListener('input', function () {
    touched = true;
    repeats();
    mark();
  });

  naming.addEventListener('submit', function (e) {
    e.preventDefault();
    if (busy) return;
    var wanted = name.value.trim();
    if (!wanted) {
      say(nameWhy, 'Give it a name.', true, true);
      name.focus();
      return;
    }
    busy = true;
    touched = true;
    save.setAttribute('aria-disabled', 'true');
    MM.api.patch('/api/tvs/' + tv.id, { name: wanted }).then(function (data) {
      clearTimeout(nameWhy.pending);
      ready({ name: data.tv.name, people: tv.people, avatars: tv.avatars });
    }, function (err) {
      if (!sentAway(err)) say(nameWhy, MM.api.messageOf(err, LATER), true, true);
    }).then(function () {
      busy = false;
      save.removeAttribute('aria-disabled');
    });
  });

  function fromAddress() {
    var found = /^#(\d{6})$/.exec(location.hash);
    // The code stays in no history.
    if (found) history.replaceState(null, '', location.pathname);
    return found ? found[1] : '';
  }

  // The same QR page, scanned again.
  window.addEventListener('hashchange', function () {
    var asked = fromAddress();
    if (!asked || busy) return;
    leaveMatch();
    naming.hidden = done.hidden = stopped.hidden = true;
    form.hidden = false;
    show(asked);
    open(asked);
  });

  var first = fromAddress();
  show(first);
  if (first) open(first);
})();
