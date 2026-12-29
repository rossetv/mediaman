/* Other copies: every copy on offer of one title in plain words, those that fit the rules apart
 * from those that do not, for an admin to take one by hand. It draws into the box its host gives it
 * and needs nothing else of the page. On MM.downloads.copies:
 *
 *   open(row, host)   *row*: a Downloads row with `copies`; of a show it carries `season`, and
 *                     `episode` where one episode is asked for, or else `seasons` and `eps`, for
 *                     a button to each season. *host*: {box, back(), chosen(answer)}.
 *                     After a choice the host is told the server's answer, then asked to go back.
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
  var PICTURES = { '2160p': '4K', '1080p': 'Full HD', '720p': 'HD', '576p': 'SD', '480p': 'Low SD' };
  function picture(p) { return PICTURES[p] || p; }
  function plural(n, one, many) { return n === 1 ? one : n + ' ' + many; }
  function canChoose(c) { return c.can_choose; }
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

  function has(c, code) { return c.why_not.some(function (w) { return w.code === code; }); }

  /* The word on a reason's button, which is also what the button counts by. */
  function label(w) { return w.short || cap(reason(w.text)); }

  function refusedAs(c, word) { return c.why_not.some(function (w) { return label(w) === word; }); }

  /* ── One copy ── */

  /* What the server says a copy does beside arriving, in sentences: what it replaces, and, of a
     pack that leaves some of the season still missing, what it does bring. */
  function does(c, pane) {
    if (!c.can_choose || c.ref) return [];
    if (pane.answer.kind === 'film') return c.replaces ? ['It replaces the film that is here.'] : [];
    var replaces = (c.replaces || []).map(function (e) { return e.number; });
    var brings = (c.takes || []).map(function (e) { return e.number; })
      .filter(function (n) { return replaces.indexOf(n) < 0; });
    var out = [];
    var count = replaces.length;
    if (count && brings.length) {
      out.push('It also replaces ' + (count === 1 ? 'episode ' + replaces[0] + ', which is here.' : 'the ' + count + ' episodes that are here.'));
    } else if (count) {
      out.push('It replaces the ' + plural(count, 'episode that is', 'episodes that are') + ' here.');
    }
    var short = lacking(pane.row, pane.answer.season).some(function (n) { return brings.indexOf(n) < 0; });
    if (c.pack && brings.length && short) {
      out.push('It brings ' + (brings.length === 1 ? 'episode ' : 'episodes ') + D.numbers(brings).replace(/–/g, ' to ') + '.');
    }
    return out;
  }

  function facts(c) {
    return [
      c.languages.length ? c.languages.join(', ') : 'Language not named',
      c.source ? cap(c.source) : '',
      c.dolby_vision && !has(c, 'dolby_vision') ? 'Dolby Vision' : '',
      inside(c),
      c.indexer
    ].filter(Boolean).join(' · ');
  }

  /* Said of the one asked for already, which has no press. */
  function onItsWay(c, answer) {
    var waits = (answer.coming || []).some(function (one) { return one.ref === c.ref && one.waits_for_room; });
    return waits ? 'This is the one waiting for room' : 'This is the one on its way';
  }

  /* One line: what the copy is in words, its size and its press; the file's own name and what
     else is worth knowing stand behind a press on the words. */
  function row(c, pane) {
    var open = pane.open === c.id;
    var id = 'cp-' + c.id;
    var what = c.picture ? picture(c.picture) : 'Picture not named';
    var head = button('cp__row', [
      el('span', 'cp__what', what),
      el('span', 'cp__facts', facts(c)),
      c.why_not.length ? el('span', 'cp__why', c.why_not.map(function (w) { return cap(reason(w.text)); }).join('. ')) : null,
      c.ref ? el('span', 'cp__now', onItsWay(c, pane.answer)) : null
    ].concat(does(c, pane).map(function (words) { return el('span', 'cp__does', words); })),
    function () { toggle(pane, c.id); }, { 'aria-expanded': String(open), 'aria-controls': id, 'data-f': c.id });
    var more = el('div', 'cp__more', [
      soft(c.release),
      c.age_days == null ? null : el('p', 'cp__from', 'Posted ' + (age(c.age_days) === 'today' ? 'today.' : age(c.age_days).replace(' old', ' ago.'))),
      c.waits_for_room ? el('p', 'cp__from', 'It waits until there is room for it.') : null,
      !c.can_choose ? el('p', 'cp__from', 'It can’t be chosen.')
        : !c.fits && !c.ref ? el('p', 'cp__from', 'Once it is here, only a copy posted later can replace it by itself.') : null
    ]);
    return el('li', 'cp' + (open ? ' is-open' : '') + (c.can_choose ? '' : ' is-never'), [
      head,
      el('span', 'cp__gb', c.size_bytes == null ? '' : D.gb(c.size_bytes)),
      actions(c, pane),
      el('div', 'cp-fold' + (open ? ' is-open' : ''), el('div', 'cp-fold__in', more), { id: id })
    ], { 'data-id': c.id });
  }

  function actions(c, pane) {
    if (c.ref) return el('div', 'cp__acts', el('span', 'cp-now', [window.MM.dom.icon('i-check'), 'This one']));
    if (!c.can_choose) return el('div', 'cp__acts');
    var err = pane.failed && pane.failed.id === c.id ? pane.failed : null;
    var busy = pane.busy === c.id;
    var get = button('btn gl-btn cp__get', busy ? [el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), 'Getting it…'] : 'Take this',
      function () { choose(pane, c); }, { 'aria-disabled': busy ? 'true' : null, 'data-changes': '', 'data-f': 'get-' + c.id });
    return el('div', 'cp__acts' + (err ? ' is-failed' : ''), [
      err ? el('p', 'cp__err', err.words, { role: 'alert', tabindex: '-1' }) : null,
      err && err.again ? button('btn gl-btn', 'Search again', function () { again(pane); }, { 'data-f': 'again-' + c.id, 'data-changes': '' }) : null,
      err && err.back ? button('btn gl-btn', 'Back to Downloads', function () { pane.host.back(); }) : null,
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
    });
  }

  /* ── The list ── */

  function summary(copies) {
    if (!copies.some(canChoose)) return copies.length === 1 ? 'One copy, and it can’t be chosen.' : copies.length + ' copies, and none can be chosen.';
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
        var word = label(w);
        if (!Object.prototype.hasOwnProperty.call(by, word)) found.push(by[word] = { word: word, text: w.text, count: 0 });
        by[word].count += 1;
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
    var pills = [{ word: '' }].concat(counts).map(function (r) {
      var on = pane.why === r.word;
      return button('fpill' + (on ? ' on' : ''), r.word ? r.word + ' ' + r.count : 'All', function (e) {
        var pressed = e.currentTarget;
        pane.why = r.word;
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
    var rows = el('div', 'cp-tools', [el('div', 'cp-pills', pills, { role: 'group', 'aria-label': 'Show by what is in the way' }), select]);
    var fold = el('div', 'gl-fold', el('div', '', rows));
    fold.inert = true;
    return el('div', 'cp-filter', [el('button', 'gl-more', 'More', { type: 'button', 'aria-expanded': 'false' }), fold]);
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
    function pass(c) { return (!pane.why || refusedAs(c, pane.why)) && (!pane.pic || c.picture === pane.pic); }
    var copies = pane.answer.copies;
    var fit = copies.filter(function (c) { return c.fits && pass(c); });
    // Those that can't be chosen stand behind a button, unless there is nothing else to show.
    var some = copies.some(canChoose);
    var not = copies.filter(function (c) { return !c.fits && (c.can_choose || !some) && pass(c); });
    var never = copies.filter(function (c) { return some && !c.can_choose; });
    function group(list) { return el('ul', 'cp-list gl-group', list.map(function (c) { return row(c, pane); })); }
    pane.results.textContent = '';
    function add(node) { pane.results.appendChild(node); }
    function rules() {
      return el('a', 'gl-link', 'Your rules', { href: '/?you=settings/libraries', 'data-you-go': 'settings/libraries' });
    }
    if (fit.length) {
      add(el('h4', 'gl-title', 'Fit your rules'));
      add(group(fit));
    }
    if (not.length) {
      add(el('h4', 'gl-title', ['Don’t fit', rules()]));
      add(group(not.slice(0, pane.max)));
    }
    if (not.length > pane.max) {
      add(button('btn gl-btn cp-more', 'Show ' + (not.length - pane.max) + ' more', function () {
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

  function seasonName(n) { return n === 0 ? 'Specials' : 'Season ' + n; }

  /* The numbers of *season*'s episodes that are nowhere to be had yet. */
  function lacking(row, season) {
    return (row.eps || []).filter(function (e) { return e.season === season && e.state === 'missing'; })
      .map(function (e) { return e.n; });
  }

  /* ── The pane ── */

  function say(pane, words) {
    pane.status.textContent = '';
    window.setTimeout(function () { pane.status.textContent = words; }, 60);
  }

  function none(pane, title, lines, press) {
    pane.body.textContent = '';
    pane.body.appendChild(el('div', 'cp-none', [el('h3', '', title)].concat(
      lines.filter(Boolean).map(function (words) { return el('p', '', words); }),
      press ? button('btn gl-btn', press, function () { again(pane); }, { 'data-changes': '' }) : null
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
    // Unless none fits, which the sum says, or a copy is already on its way.
    pane.best.hidden = !copies.some(function (c) { return c.fits; }) || !!(answer.coming || []).length;
    pane.results = el('div', 'cp-results');
    pane.body.appendChild(el('div', 'cp-top', [
      el('p', 'cp-sum', words),
      button('gl-link cp-again', 'Search again', function () { again(pane); }, { 'data-changes': '' })
    ]));
    notes(answer).forEach(function (note) { pane.body.appendChild(note); });
    var some = copies.some(canChoose);
    var others = copies.filter(function (c) { return !c.fits && (c.can_choose || !some); });
    if (copies.length > FEW) pane.body.appendChild(tools(pane, others));
    pane.body.appendChild(pane.results);
    draw(pane);
    say(pane, words);
  }

  /* What to do about an error, where the server's sentence does not say it itself. */
  function advice(err) {
    switch (err.error) {
      case 'day_used':
        var when = D.when((err.data || {}).again_at);
        return { next: when ? 'Searches start again ' + when + '.' : '', wait: !!when };
      case 'not_tracked': return { next: '', wait: true };
      case 'bad_scope':
      case 'no_such_episode': return { next: 'Go back to Downloads.', wait: true };
      case 'search_again':
      case 'gone': return { next: '', again: true };
      case 'already_coming': return { next: '', back: true };
      case 'no_room':
      case 'cannot_choose': return { next: 'Choose another copy.' };
      case 'unavailable': return { next: /try again/i.test(err.message) ? '' : 'Try again, or choose another copy.' };
      default: return { next: '' };
    }
  }

  /* Has the sources asked anew. The button pressed goes, so the keyboard is taken to the title, as
     when the list was opened. */
  function again(pane) {
    delete pane.found[pane.season];
    pane.title.focus({ preventScroll: true });
    look(pane, true);
  }

  /* Shows the copies of the season that is chosen: those known, else it asks for them; *anew*, not
     for those the server found a moment ago. */
  function look(pane, anew) {
    var season = pane.season;
    window.clearTimeout(pane.slow);
    pane.answer = pane.results = pane.failed = pane.open = null;
    pane.why = pane.pic = '';
    pane.max = FIRST;
    pane.dead = false;
    if (pane.found[season]) return show(pane, pane.found[season]);
    if (!pane.sent[season]) ask(pane, season, anew);
    waiting(pane, pane.sent[season]);
  }

  function waiting(pane, since) {
    pane.best.hidden = true;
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
    }, Math.max(0, since + SLOW_MS - Date.now()));
  }

  function ask(pane, season, anew) {
    var asked = [];
    if (season != null) {
      var numbers = lacking(pane.row, season);
      var episode = pane.several ? (numbers.length === 1 ? numbers[0] : null) : pane.row.episode;
      asked.push('season=' + season);
      if (episode != null) asked.push('episode=' + episode);
    }
    if (anew) asked.push('again=1');
    var signal = pane.asking.signal;
    pane.sent[season] = Date.now();
    // Sent once, as each search counts against the day's: a keepalive read is never asked again.
    window.MM.api.get(pane.url + (asked.length ? '?' + asked.join('&') : ''), { signal: signal, limit: LIMIT_MS, keepalive: true }).then(function (answer) {
      if (signal.aborted) return;
      delete pane.sent[season];
      pane.found[season] = answer;
      if (pane.season !== season) return;
      window.clearTimeout(pane.slow);
      show(pane, answer);
    }, function (err) {
      if (signal.aborted) return;
      delete pane.sent[season];
      if (pane.season !== season) return;
      window.clearTimeout(pane.slow);
      var told = advice(err);
      var title = err.error === 'day_used' ? 'Today’s searches are used up' : err.error === 'no_answer' ? 'Nobody answered' : 'The search could not be made';
      none(pane, title, [window.MM.api.messageOf(err, 'No reason came back.'), told.next], told.wait ? '' : 'Try again');
    });
  }

  /* A button to each season, where more than one is waited for. */
  function seasonButtons(pane, seasons, head) {
    var buttons = seasons.map(function (n) {
      var on = n === pane.season;
      return button('fpill' + (on ? ' on' : ''), seasonName(n), function (e) {
        var pressed = e.currentTarget;
        if (n === pane.season) return;
        pane.season = n;
        Array.prototype.forEach.call(pressed.parentNode.children, function (other) {
          other.classList.toggle('on', other === pressed);
          other.setAttribute('aria-pressed', String(other === pressed));
        });
        head(n);
        look(pane);
      }, { 'aria-pressed': String(on) });
    });
    return el('div', 'cp-seasons', buttons, { role: 'group', 'aria-label': 'Season' });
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
      // A copy listed is gone, so what was found before is told no more.
      if (told.again) pane.found = {};
      // Without an answer it is not known that nothing changed.
      var said = window.MM.api.messageOf(err, 'That didn’t go through.');
      var unchanged = err.status && said.indexOf('Nothing changed') < 0 ? 'Nothing changed.' : '';
      var words = [said, told.next, unchanged].filter(Boolean).join(' ');
      pane.busy = null;
      if (now !== pane || pane.answer !== answer) {
        window.UIFeedback.error(words);
        return;
      }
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

  function open(shown, host) {
    if (!shown.copies) return;
    close();
    var show = shown.kind === 'show';
    var seasons = show ? shown.seasons || [] : [];
    var several = seasons.length > 1;
    var season = !show ? null : !several ? shown.season
      : seasons.filter(function (n) { return lacking(shown, n).length; }).concat(seasons)[0];
    var title = el('h3', 'cp-title', shown.title, { tabindex: '-1' });
    var part = el('p');
    var best = el('p', 'cp-best', 'mediaman takes the best that fits your rules.');
    function head(n) {
      var numbers = lacking(shown, n);
      var episode = several ? (numbers.length === 1 ? numbers[0] : null) : shown.episode;
      // Where there are buttons, they name the season.
      part.textContent = !show || n == null ? '' : several ? (episode == null ? '' : 'Episode ' + episode)
        : seasonName(n) + (episode == null ? '' : ', episode ' + episode);
      part.hidden = !part.textContent;
    }
    head(season);
    var pane = now = {
      row: shown,
      host: host,
      url: '/api/downloads/' + encodeURIComponent(shown.key.replace(/:better$/, '')) + '/copies',
      season: season,
      several: several,
      found: {},
      sent: {},
      asking: new window.AbortController(),
      title: title,
      best: best,
      status: el('p', 'sr-only', null, { role: 'status' }),
      body: el('div')
    };
    host.box.textContent = '';
    host.box.appendChild(el('div', 'cp-pane', [
      el('header', 'cp-head cp-lead', [
        D.poster ? D.poster(shown.title, shown.kind, shown.poster_url, 'cp-art') : null,
        el('div', 'gl-lead', [title, part, best, several ? seasonButtons(pane, seasons, head) : null])
      ]),
      pane.status,
      pane.body
    ]));
    title.focus({ preventScroll: true });
    look(pane);
  }

  function close() {
    if (!now) return;
    now.asking.abort();
    window.clearTimeout(now.slow);
    now = null;
  }

  D.copies = { open: open, close: close };
})();
