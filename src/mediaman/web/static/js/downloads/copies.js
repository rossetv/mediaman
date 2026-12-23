/* "See the copies": every copy on offer of one title, for an admin to pick one by hand. It draws
 * into the box its host gives it and needs nothing else of the page. On MM.downloads.copies:
 *
 *   open(row, host)   *row*: a Downloads row with `copies`; of a show it carries `season`, and
 *                     `episode` where one episode is asked for. *host*: {box, back(), wide(on),
 *                     chosen(answer)}. After a choice the host is told the server's answer, then
 *                     asked to go back.
 *   close()           drops a search still under way
 *
 * Needs core/api.js, core/dom.js, downloads/say.js and ui-feedback.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;

  var SLOW_MS = 3500;
  var LIMIT_MS = 40000; // a search takes up to about 25 seconds
  var FEW = 8; // no more copies than this need no filters
  var FIRST = 20; // shown of those that do not fit, and MORE at each press
  var MORE = 40;

  var now = null; // the pane that is open

  function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  /* A reason without its "it is", as it reads in a list of them. */
  function reason(text) {
    return text.replace(/^it (is|contains|was) /, function (all, verb) { return verb === 'contains' ? 'contains ' : ''; });
  }
  function picture(p) { return p === '2160p' ? '4K' : p; }
  function plural(n, one, many) { return n === 1 ? one : n + ' ' + many; }
  function button(className, content, onClick, attrs) {
    var b = el('button', className, content, attrs);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  }

  function age(days) {
    if (days == null) return '';
    if (days < 1) return 'today';
    if (days < 60) return plural(days, '1 day', 'days') + ' old';
    if (days < 700) return Math.round(days / 30) + ' months old';
    return Math.round(days / 365) + ' years old';
  }

  /* The name without the title everybody knows, so that the end that tells them apart shows. */
  function tail(name, title) {
    function bare(word) { return word.toLowerCase().replace(/[!-\/:-@\[-`{-~’]/g, ''); }
    var words = title.split(/\s+/).map(bare).filter(Boolean);
    var token = /[^\s._]+/g;
    for (var i = 0; i < words.length; i++) {
      var found = token.exec(name);
      if (!found || bare(found[0]) !== words[i]) return name;
    }
    return name.slice(token.lastIndex).replace(/^[\s._-]+/, '').replace(/^\(?(19|20)\d\d\)?[\s._-]+/, '') || name;
  }

  /* A long name breaks after its dots and dashes. */
  function soft(name) {
    var p = el('p', 'cp__full');
    name.split(/([.\-_])/).forEach(function (bit, i) {
      if (bit) p.appendChild(document.createTextNode(bit));
      if (i % 2) p.appendChild(el('wbr'));
    });
    return p;
  }

  function inside(c) {
    if (c.pack) return 'Whole season';
    var numbers = (c.episodes || []).map(function (e) { return e.number; });
    return numbers.length ? (numbers.length > 1 ? 'Episodes ' : 'Episode ') + D.numbers(numbers) : '';
  }

  /* One button's worth of reasons: a code, told apart where the server words two of its kinds. */
  function kind(w) { return w.short ? w.code + ' ' + w.short : w.code; }

  function has(c, wanted) { return c.why_not.some(function (w) { return kind(w) === wanted; }); }

  /* For a server that sends no short word; "size" is too large or too small. */
  var SHORT = { size: 'Wrong size', dolby_vision: 'Dolby Vision' };

  function label(r) {
    return r.short || (Object.prototype.hasOwnProperty.call(SHORT, r.code) ? SHORT[r.code] : cap(reason(r.text)));
  }

  /* ── One copy ── */

  function facts(c) {
    return [
      inside(c),
      c.dolby_vision && !has(c, 'dolby_vision') ? 'Dolby Vision' : '',
      c.languages.length ? c.languages.join(', ') : 'Language not named',
      age(c.age_days)
    ].filter(Boolean).join(' · ');
  }

  function row(c, pane) {
    var open = pane.open === c.id;
    var id = 'cp-' + c.id;
    var what = [c.picture ? el('b', '', picture(c.picture)) : '', c.picture ? ' ' : '',
      c.source ? cap(c.source) : c.picture ? '' : 'Picture not named'];
    var name = el('span', 'cp__name', tail(c.release, pane.row.title), { 'aria-hidden': open ? 'true' : null });
    var head = button('cp__row', [
      el('span', 'cp__what', what),
      el('span', 'cp__gb', c.size_bytes == null ? '' : D.gb(c.size_bytes)),
      el('span', 'cp__facts', facts(c)),
      c.why_not.length ? el('span', 'cp__why', c.why_not.map(function (w) { return cap(reason(w.text)); }).join('. ')) : null,
      c.ref ? el('span', 'cp__now', 'This is the one on its way') : null,
      name
    ], function () { toggle(pane, c.id); }, { 'aria-expanded': String(open), 'aria-controls': id, 'data-f': c.id });
    var from = (c.indexer ? 'From ' + c.indexer + '.' : '') + (c.waits_for_room ? ' It waits until there is room for it.' : '');
    var more = el('div', 'cp__more', [
      soft(c.release),
      from ? el('p', 'cp__from', from.trim()) : null,
      !c.can_choose ? el('p', 'cp__from', 'It can’t be chosen.')
        : !c.fits && !c.ref ? el('p', 'cp__from', 'Once it is here, only a copy posted later can replace it by itself.') : null,
      c.can_choose && !c.ref ? actions(c, pane) : null
    ]);
    return el('li', 'cp' + (open ? ' is-open' : '') + (c.can_choose ? '' : ' is-never'), [
      head,
      el('div', 'cp-fold' + (open ? ' is-open' : ''), el('div', 'cp-fold__in', more), { id: id })
    ], { 'data-id': c.id });
  }

  function actions(c, pane) {
    var err = pane.failed && pane.failed.id === c.id ? pane.failed : null;
    var busy = pane.busy === c.id;
    var get = button('btn btn--primary cp__get', busy ? [el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), 'Getting it…'] : 'Get this copy',
      function () { choose(pane, c); }, { 'aria-disabled': busy ? 'true' : null, 'data-f': 'get-' + c.id });
    return el('div', 'cp__acts', [
      err ? el('p', 'cp__err', err.words, { role: 'alert', tabindex: '-1' }) : null,
      err && err.again ? button('btn btn--secondary', 'Search again', function () { search(pane); }, { 'data-f': 'again-' + c.id }) : null,
      err && err.back ? button('btn btn--secondary', 'Back to Downloads', function () { pane.host.back(); }) : null,
      err && (err.again || err.back) ? null : get
    ]);
  }

  /* Opened and shut in place, so that the fold moves and the keyboard stays. */
  function toggle(pane, id) {
    pane.open = pane.open === id ? null : id;
    Array.prototype.forEach.call(pane.results.querySelectorAll('.cp'), function (li) {
      var on = li.getAttribute('data-id') === pane.open;
      li.classList.toggle('is-open', on);
      li.querySelector('.cp-fold').classList.toggle('is-open', on);
      li.querySelector('.cp__row').setAttribute('aria-expanded', String(on));
      if (on) li.querySelector('.cp__name').setAttribute('aria-hidden', 'true');
      else li.querySelector('.cp__name').removeAttribute('aria-hidden');
    });
  }

  /* ── The list ── */

  function summary(copies) {
    var fit = copies.filter(function (c) { return c.fits; }).length;
    var words = plural(copies.length, 'One copy', 'copies') +
      (fit ? ', ' + fit + (fit === 1 ? ' fits' : ' fit') + ' your rules.' : ', none fits your rules.');
    var rest = copies.filter(function (c) { return !c.fits && c.can_choose; });
    var top = reasons(rest)[0];
    if (copies.length > FEW && top) {
      words += ' For ' + (top.count > rest.length / 2 ? 'most' : 'many') + ' of the others: ' + reason(top.text) + '.';
    }
    return words;
  }

  /* What is in the way of *copies*, the commonest first. */
  function reasons(copies) {
    var found = [];
    var by = {};
    copies.forEach(function (c) {
      c.why_not.forEach(function (w) {
        var key = kind(w);
        if (!Object.prototype.hasOwnProperty.call(by, key)) found.push(by[key] = { key: key, code: w.code, text: w.text, short: w.short, count: 0 });
        by[key].count += 1;
      });
    });
    return found.sort(function (a, b) { return b.count - a.count; });
  }

  function notes(answer) {
    var out = [];
    var coming = answer.coming || [];
    if (coming.some(function (c) { return !c.waits_for_room; })) out.push('A copy is downloading now. To get another, stop that one in Downloads first.');
    else if (coming.length) out.push('A copy is waiting for room. A new choice takes its place.');
    if (answer.unheard.length) out.push('Not every source could be asked. ' + unheard(answer.unheard));
    if (answer.left_out) out.push(plural(answer.left_out, 'One more copy is', 'more copies are') + ' not listed.');
    return out.map(function (words) { return el('p', 'cp-note', words); });
  }

  function unheard(sources) {
    return sources.map(function (s) {
      return s.name + (s.why === 'day_used' ? ' is at its limit for today.' : ' didn’t answer.');
    }).join(' ');
  }

  function tools(pane, others) {
    var counts = reasons(others);
    var pics = ['2160p', '1080p', '720p', '576p', '480p'].filter(function (p) {
      return pane.answer.copies.some(function (c) { return c.picture === p; });
    });
    var pills = [{ key: '' }].concat(counts).map(function (r) {
      var on = pane.why === r.key;
      return button('fpill' + (on ? ' on' : ''), r.key ? label(r) + ' ' + r.count : 'All', function (e) {
        var pressed = e.currentTarget;
        pane.why = r.key;
        Array.prototype.forEach.call(pressed.parentNode.children, function (other) {
          other.classList.toggle('on', other === pressed);
          other.setAttribute('aria-pressed', String(other === pressed));
        });
        filtered(pane);
      }, { 'aria-pressed': String(on) });
    });
    var select = el('select', 'inp cp-pic', [el('option', '', 'Any picture', { value: '' })].concat(pics.map(function (p) {
      return el('option', '', picture(p), { value: p });
    })), { 'aria-label': 'Picture' });
    select.addEventListener('change', function () { pane.pic = select.value; filtered(pane); });
    return el('div', 'cp-tools', [el('div', 'cp-pills', pills, { role: 'group', 'aria-label': 'Show by what is in the way' }), select]);
  }

  function filtered(pane) {
    pane.max = FIRST;
    pane.open = null;
    draw(pane);
    say(pane, plural(pane.results.querySelectorAll('.cp').length, 'One copy', 'copies') + ' shown');
  }

  /* The groups of copies, drawn anew; the keyboard keeps its place. */
  function draw(pane) {
    var had = document.activeElement && pane.results.contains(document.activeElement) && document.activeElement.getAttribute('data-f');
    var filtering = !!(pane.why || pane.pic);
    function pass(c) { return (!pane.why || has(c, pane.why)) && (!pane.pic || c.picture === pane.pic); }
    var copies = pane.answer.copies;
    var fit = copies.filter(function (c) { return c.fits && pass(c); });
    var not = copies.filter(function (c) { return !c.fits && c.can_choose && pass(c); });
    var never = copies.filter(function (c) { return !c.fits && !c.can_choose; });
    function group(list) { return el('ul', 'cp-list', list.map(function (c) { return row(c, pane); })); }
    pane.results.textContent = '';
    function add(node) { pane.results.appendChild(node); }
    if (fit.length) {
      add(el('h4', 'yo-group__head', 'Fit your rules, best first'));
      add(group(fit));
    }
    if (not.length) {
      if (fit.length) add(el('h4', 'yo-group__head', 'Don’t fit'));
      add(group(not.slice(0, pane.max)));
    }
    if (not.length > pane.max) {
      add(button('btn btn--ghost cp-more', 'Show ' + (not.length - pane.max) + ' more', function () {
        var next = not[pane.max].id;
        pane.max += MORE;
        draw(pane);
        focus(pane, next);
      }));
    } else if (never.length && !filtering) {
      add(button('cp-dead', [el('span', '', never.length + ' more can’t be chosen'), window.MM.dom.icon('i-chevron-down')], function () {
        pane.dead = !pane.dead;
        draw(pane);
      }, { 'aria-expanded': String(pane.dead), 'data-f': 'dead' }));
      if (pane.dead) add(group(never));
    }
    if (filtering && !fit.length && !not.length) add(el('p', 'cp-note', 'No copy to show here. Try another picture.'));
    if (had) focus(pane, had);
  }

  function focus(pane, key) {
    var node = window.MM.dom.findByAttr(pane.results, 'data-f', key);
    if (node) node.focus({ preventScroll: true });
  }

  /* ── The pane ── */

  function say(pane, words) {
    pane.status.textContent = '';
    window.setTimeout(function () { pane.status.textContent = words; }, 60);
  }

  function none(pane, title, lines, again) {
    pane.body.textContent = '';
    pane.body.appendChild(el('div', 'cp-none', [el('h3', '', title)].concat(
      lines.filter(Boolean).map(function (words) { return el('p', '', words); }),
      again ? button('btn btn--secondary', again, function () { search(pane); }) : null
    )));
    say(pane, [title].concat(lines.filter(Boolean)).join('. '));
  }

  function show(pane, answer) {
    pane.answer = answer;
    pane.body.textContent = '';
    var copies = answer.copies;
    if (!copies.length) {
      if (answer.unheard.length) return none(pane, 'Not every source could be asked', [unheard(answer.unheard)], 'Try again');
      var out = pane.row.state === 'later' && pane.row.out;
      var when = D.when(answer.next_look);
      return none(pane, 'No copies anywhere yet',
        [out ? 'It is out on ' + window.MM.dom.day(out) + '. mediaman gets it then.' : when ? 'mediaman looks again ' + when + ', by itself.' : ''], 'Look again now');
    }
    var words = summary(copies);
    pane.results = el('div', 'cp-results');
    pane.body.appendChild(el('p', 'cp-sum', words));
    notes(answer).forEach(function (note) { pane.body.appendChild(note); });
    var others = copies.filter(function (c) { return !c.fits && c.can_choose; });
    if (copies.length > FEW) pane.body.appendChild(tools(pane, others));
    pane.body.appendChild(pane.results);
    draw(pane);
    say(pane, words);
  }

  /* What to do about an error of *code*: words to add, and the button that does it. */
  function advice(err) {
    var data = err.data || {};
    switch (err.error) {
      case 'too_many_requests':
        var s = data.retry_after;
        return { next: 'Try again in ' + (!s ? 'a moment' : s < 90 ? plural(s, '1 second', 'seconds') : Math.ceil(s / 60) + ' minutes') + '.' };
      case 'day_used':
        var when = D.when(data.again_at);
        return { next: when ? 'Searches start again ' + when + '.' : '', wait: !!when };
      case 'engine_starting': return { next: 'Try again in a moment.' };
      case 'not_ready': return { next: 'An admin finishes the import in Settings.', wait: true };
      case 'not_tracked': return { next: 'Press Get on its page first.', wait: true };
      case 'bad_scope':
      case 'no_such_episode': return { next: 'Go back to Downloads.', wait: true };
      case 'search_again':
      case 'gone': return { next: '', again: true };
      case 'already_coming': return { next: 'Stop that one in Downloads first.', back: true };
      case 'no_room':
      case 'cannot_choose': return { next: 'Choose another copy.' };
      case 'removed': return { next: 'Ask for it again first.' };
      case 'unavailable': return { next: 'Try again, or choose another copy.' };
      default: return { next: '' };
    }
  }

  function search(pane) {
    drop(pane);
    var asking = pane.asking = new window.AbortController();
    var url = pane.url;
    if (pane.row.kind === 'show') {
      url += '?season=' + pane.row.season + (pane.row.episode == null ? '' : '&episode=' + pane.row.episode);
    }
    pane.answer = pane.results = pane.failed = pane.open = pane.busy = null;
    pane.why = pane.pic = '';
    pane.max = FIRST;
    pane.dead = false;
    pane.body.textContent = '';
    var line = el('p', 'cp-sum', 'Looking for copies…');
    pane.body.appendChild(line);
    var wait = el('div', 'cp-wait', null, { 'aria-hidden': 'true' });
    for (var i = 0; i < 5; i++) wait.appendChild(el('span', 'skel'));
    pane.body.appendChild(wait);
    say(pane, line.textContent);
    pane.slow = window.setTimeout(function () {
      line.textContent = 'Still looking. It can take up to half a minute.';
      say(pane, line.textContent);
    }, SLOW_MS);
    // Sent once, as each search counts against the day's: a keepalive read is never asked again.
    window.MM.api.get(url, { signal: asking.signal, limit: LIMIT_MS, keepalive: true }).then(function (answer) {
      if (asking.signal.aborted) return;
      window.clearTimeout(pane.slow);
      show(pane, answer);
    }, function (err) {
      if (asking.signal.aborted) return;
      window.clearTimeout(pane.slow);
      var told = advice(err);
      var title = err.error === 'day_used' ? 'Today’s searches are used up' : err.error === 'no_answer' ? 'Nobody answered' : 'The search could not be made';
      none(pane, title, [window.MM.api.messageOf(err, 'No reason came back.'), told.next], told.wait ? '' : 'Try again');
    });
  }

  function choose(pane, c) {
    if (pane.busy) return;
    var answer = pane.answer;
    pane.busy = c.id;
    pane.failed = null;
    redraw(pane, c);
    window.MM.api.post(pane.url, { id: c.id, season: answer.season, episode: answer.episode }).then(function (got) {
      pane.host.chosen(got);
      // Left while it was on its way, the host is where the person went.
      if (now === pane) pane.host.back();
    }, function (err) {
      var told = advice(err);
      // Without an answer it is not known that nothing changed.
      var words = [window.MM.api.messageOf(err, 'That didn’t go through.'), told.next, err.status ? 'Nothing changed.' : ''].filter(Boolean).join(' ');
      if (now !== pane || pane.answer !== answer) {
        window.UIFeedback.error(words);
        return;
      }
      pane.busy = null;
      pane.failed = { id: c.id, words: words, again: told.again, back: told.back };
      redraw(pane, c);
    });
  }

  /* The presses of one copy, drawn anew. */
  function redraw(pane, c) {
    var li = window.MM.dom.findByAttr(pane.results, 'data-id', c.id);
    if (!li) return;
    var old = li.querySelector('.cp__acts');
    var held = old.contains(document.activeElement);
    var fresh = actions(c, pane);
    old.replaceWith(fresh);
    if (held) (fresh.querySelector('.cp__err') || fresh.querySelector('button')).focus({ preventScroll: true });
  }

  function drop(pane) {
    if (pane.asking) pane.asking.abort();
    window.clearTimeout(pane.slow);
  }

  function open(shown, host) {
    if (!shown.copies) return;
    close();
    var title = el('h3', 'cp-title', shown.title, { tabindex: '-1' });
    var part = shown.kind !== 'show' ? '' : (shown.season === 0 ? 'Specials' : 'Season ' + shown.season) +
      (shown.episode == null ? '' : ', episode ' + shown.episode);
    var pane = now = {
      row: shown,
      host: host,
      url: '/api/downloads/' + encodeURIComponent(shown.key.replace(/:better$/, '')) + '/copies',
      status: el('p', 'sr-only', null, { role: 'status' }),
      body: el('div')
    };
    host.box.textContent = '';
    host.box.appendChild(el('div', 'cp-pane', [
      el('header', 'cp-head', [title, part ? el('p', '', part) : null]),
      pane.status,
      pane.body
    ]));
    host.wide(true);
    title.focus({ preventScroll: true });
    search(pane);
  }

  function close() {
    if (!now) return;
    drop(now);
    now = null;
  }

  D.copies = { open: open, close: close };
})();
