/**
 * settings/files/doubts.js — To check: the numbers in doubt, answered a show at a time,
 * and the files that are another show's of the same name, or may be (a show's one question and
 * its moves are mixed.js's).
 *
 * An answer is checked with the server first and then sent late (F.later), so that Undo takes it
 * back by never sending it. A show's rows are built as they come into view: a library can have
 * hundreds in doubt at once.
 */
(function () {
  'use strict';

  var F = MM.settings.files;
  var READ = '/api/engine/numbering-review';
  var SETTLE = '/api/engine/numbering-review/settle';
  var PAGE = 12;
  var MANY = 20; // past this each show is shut until opened
  var SILENT = 'mediaman didn’t answer. ';
  var NO_ANSWER = SILENT + 'Check these again.';

  var REPLACING = 'Files being replaced';

  // Why the server holds a number in doubt, by how its reason begins.
  var WHY = [
    [/^the sources number this episode differently/, 'The two episode guides don’t agree on the number.'],
    [/^(TVmaze|TMDB) has no episode at this number/, 'One of the two episode guides has nothing here.'],
    [/^the sources give different air dates/, 'The two episode guides don’t agree on the air date.'],
    [/^the sources give this number another episode's title/, 'The two episode guides put different episodes here.'],
    [/^absolute number \d+/, 'Two episodes would get the same running number.'],
    [/^no source gives this new episode an absolute number/, 'The episode guides give no running number.'],
    [/^TVmaze (was not consulted|does not confirm)/, 'A second episode guide doesn’t confirm the number.'],
    [/^the source numbers this filed episode/, 'The episode guide gives another number.'],
    [/^the source now gives this number to another episode/, 'The episode guide now gives the number to another episode.'],
    [/^the source gave this number to another episode/, 'The episode guide gave the number to another episode for a while.'],
    [/^the source lists an episode at this number/, 'The episode guide has an episode here that doesn’t fit.'],
    [/^the source listed an episode at this number/, 'The episode guide had an episode here that didn’t fit.'],
    [/^the source lists a new episode at this number/, 'The episode guide has a new episode here that doesn’t fit.'],
    [/^a new episode the stored numbering cannot place/, 'A new episode that doesn’t fit your numbers.'],
    [/^another episode shares this one's id/, 'Two episodes share one entry in the episode guide.'],
    [/^the source no longer lists this episode/, 'The episode guide no longer lists it.'],
    [/^the picked episode group leaves this episode out/, 'The episode order picked for the show leaves it out.'],
    [/^Flagged for you to check/, 'Flagged for you to check.']
  ];
  var UNSURE = 'mediaman isn’t sure of the number.';
  // The reasons that are a difference of numbers, which the numbers themselves say better.
  var NUMBERED = [WHY[0][1], WHY[7][1]];

  var list = null; // as the server gave it
  var others = []; // files that are another title's, or may be, as the server gave them
  var mixed = []; // the shows asked about as a whole, as the server gave them
  var moves = []; // and the moves of their files
  var cards = null; // what draws those two, for the view that is open
  var reads = 0; // the reads of the files, so that one overtaken is dropped
  var again = 0; // the timer of the next quiet one
  var filesShown = PAGE;
  var settling = new Map(); // whether each file being saved is to be replaced, by keyOf
  var failed = false;
  var taken = new Set(); // answered, so not asked again
  var sent = []; // answered and heard back: a read begun from now on no longer holds them
  var busy = new Set(); // shows whose answers are being checked
  var choice = new Map();
  var typed = new Map(); // [season, episode] as typed, by episode
  var errors = new Map(); // by episode id, or 'show-<id>'
  var view = null;
  var heading = ''; // the view's, which stays while it is open
  var goTo = null; // where the focus goes once a read has drawn the files: a file's key, or ''
  var many = false;
  var opened = new Set(); // shows opened while many
  var unfolded = new Set(); // shows gone through one by one

  function code(season, episode) { return 'S' + season + ' E' + episode; }

  function make(html) {
    var box = document.createElement('div');
    box.innerHTML = html;
    return box.firstElementChild;
  }

  function offered(x) {
    return x.source_season !== null && x.source_episode !== null &&
      (x.source_season !== x.season_number || x.source_episode !== x.episode_number);
  }

  function nameOf(x) { return x.title || 'Episode ' + x.episode_number; }

  /* Another episode has its number, and the guide offers no other to go by. */
  function held(x) { return !!x.taken_by && !offered(x); }

  /* Why the number is in doubt, as markup. */
  function whyOf(x) {
    if (held(x)) return '“' + F.esc(x.taken_by) + '” has the same number.';
    var reason = x.reason || '';
    for (var i = 0; i < WHY.length; i++) {
      if (WHY[i][0].test(reason)) return WHY[i][1];
    }
    return UNSURE;
  }

  /* What is still to be answered, by show. */
  function shows() {
    var out = [];
    var by = {};
    (list || []).forEach(function (x) {
      if (taken.has(x.episode_id)) return;
      var show = by[x.series_id];
      if (!show) {
        show = by[x.series_id] = { id: x.series_id, title: x.series_title, eps: [] };
        out.push(show);
      }
      show.eps.push(x);
    });
    return out;
  }

  function total(of) { return of.reduce(function (n, show) { return n + show.eps.length; }, 0); }

  /* The path of a file's answer, which no other file has: a film's may have the id of an episode's. */
  function keyOf(x) { return (x.film ? 'other-films/' : 'other-shows/') + x.file_id; }

  /* How many titles the rows of files, and the whole shows' questions and moves, are of. */
  function titles(rows, ofShows) {
    return new Set(rows.map(function (x) { return (x.film ? 'film-' : 'show-') + x.title_id; })
      .concat(ofShows.map(function (x) { return 'show-' + x.series_id; }))).size;
  }

  /* The count on the home view and in the section list is of what is left here. */
  function recount() {
    var left = shows();
    var asking = others.filter(function (x) { return x.asks; });
    F.data.doubts = {
      episodes: total(left),
      shows: left.slice(0, 3).map(function (show) { return show.title; }),
      show_count: left.length,
      other_files: titles(others, mixed.concat(moves)),
      files_to_check: titles(asking, mixed.filter(function (q) { return q.state === 'asks'; }))
    };
    F.nav();
  }

  /* ── Answers ── */

  function chosen(x) {
    var pick = choice.get(x.episode_id) || 'keep';
    return pick === 'src' && !offered(x) ? 'keep' : pick;
  }

  /* The choice all of a show's episodes are held to, or '' where they differ. */
  function chosenForAll(show) {
    var first = chosen(show.eps[0]);
    return show.eps.every(function (x) { return chosen(x) === first; }) ? first : '';
  }

  function placeOf(x) {
    var pick = chosen(x);
    if (pick === 'src') return [x.source_season, x.source_episode];
    if (pick === 'own') {
      var own = typed.get(x.episode_id) || [String(x.season_number), ''];
      return [own[0] === '' ? null : Number(own[0]), Number(own[1]) || null];
    }
    return [x.season_number, x.episode_number];
  }

  function moved(x) {
    var place = placeOf(x);
    return place[0] !== x.season_number || place[1] !== x.episode_number;
  }

  function answerOf(x) {
    var place = placeOf(x);
    return chosen(x) === 'keep' ? { episode_id: x.episode_id }
      : { episode_id: x.episode_id, season_number: place[0], episode_number: place[1] };
  }

  /* The first episode whose answer cannot be sent, and why. Two that only keep a number they
     share are the server's to judge. */
  function clash(show) {
    var seen = {};
    for (var i = 0; i < show.eps.length; i++) {
      var x = show.eps[i];
      var place = placeOf(x);
      if (place[0] === null || place[1] === null) return [x, 'Type a season and an episode.'];
      var at = code(place[0], place[1]);
      var y = seen[at];
      if (y && (moved(x) || moved(y))) {
        var mine = moved(x) ? x : y;
        return [mine, at + ' is also “' + nameOf(mine === x ? y : x) + '”. Each needs its own number.'];
      }
      seen[at] = x;
    }
    return null;
  }

  function taking(left) {
    var at = code(left.number[0], left.number[1]);
    // The server says "another episode" for one it has no title of.
    return (left.by === 'another episode' ? at + ' is another episode’s number too' : at + ' is also “' + left.by + '”') +
      '. Each needs its own number.';
  }

  /* *then* is what to do about it, where that is not NO_ANSWER's. */
  function wordsOf(err, then) {
    var silent = then ? SILENT + then : NO_ANSWER;
    return err && err.status && err.status < 500 ? MM.api.messageOf(err, silent) : silent;
  }

  /* Takes the answered episodes off the page and says so with Undo. */
  function send(message, payload, ids) {
    var title = {};
    shows().forEach(function (show) { title[show.id] = show.title; });
    ids.forEach(function (id) { taken.add(id); });
    recount();
    F.later(message, { method: 'POST', url: SETTLE, body: { check: false, shows: payload } }, function () {
      back(ids);
    }).then(function (got) {
      if (!got) return;
      sent = sent.concat(ids);
      if (!got.left.length) return;
      got.left.forEach(function (left) { errors.set(left.episode_id, taking(left)); });
      window.UIFeedback.error(title[got.left[0].series_id] + ': ' + taking(got.left[0]));
      // A show a move clashed in was not changed at all: only the server knows what is settled.
      read();
    }, function (err) {
      var words = wordsOf(err);
      payload.forEach(function (show) { errors.set('show-' + show.series_id, words); });
      back(ids);
      window.UIFeedback.error(words);
    });
  }

  function back(ids) {
    ids.forEach(function (id) { taken.delete(id); });
    recount();
    paint();
  }

  /* ── A show's card ── */

  function lineHtml(x, mixed) {
    var id = x.episode_id;
    var own = typed.get(id) || [String(x.season_number), ''];
    var options = [['keep', 'Keep ' + code(x.season_number, x.episode_number)]];
    if (offered(x)) options.push(['src', code(x.source_season, x.source_episode)]);
    options.push(['own', 'Other']);
    function box(label, value, length) {
      return '<label>' + label + '<input class="inp inp--num" inputmode="numeric" maxlength="' + length + '" value="' + F.esc(value) + '"></label>';
    }
    return '<li class="stxl-ep" data-ep="' + id + '"><div class="stxl-ep__t"><span class="stxl-ep__n">' + F.esc(nameOf(x)) + '</span>' +
      (x.has_file ? '' : '<span class="stxl-ep__f">No file yet</span>') +
      (mixed ? '<small class="stxl-ep__why">' + whyOf(x) + '</small>' : '') + '</div>' +
      F.seg('ep', options, chosen(x), 'Number for ' + nameOf(x)) +
      F.foldHtml('<div class="stxl-own">' + box('Season', own[0], 3) + box('Episode', own[1], 4) + '</div>', chosen(x) === 'own', 'data-own') +
      '<p class="stxl-err" role="alert"' + (errors.has(id) ? '>' + F.esc(errors.get(id)) : ' hidden>') + '</p></li>';
  }

  function line(x, mixed, changed) {
    var row = make(lineHtml(x, mixed));
    var fold = row.querySelector('[data-own]');
    var inputs = Array.prototype.slice.call(row.querySelectorAll('input'));
    var err = row.querySelector('.stxl-err');
    function clear() {
      errors.delete(x.episode_id);
      err.hidden = true;
      inputs.forEach(function (input) { input.removeAttribute('aria-invalid'); });
    }
    F.wireSeg(row.querySelector('[data-seg="ep"]'), function (pick) {
      clear();
      choice.set(x.episode_id, pick);
      changed();
      F.fold(fold, pick === 'own');
      if (pick === 'own') inputs[1].focus({ preventScroll: true });
    });
    inputs.forEach(function (input) {
      input.addEventListener('input', function () {
        input.value = input.value.replace(/\D/g, '');
        typed.set(x.episode_id, [inputs[0].value, inputs[1].value]);
        clear();
      });
    });
    return row;
  }

  function span(a, b) {
    if (a[0] === b[0] && a[1] === b[1]) return code(a[0], a[1]);
    return code(a[0], a[1]) + ' to ' + (a[0] === b[0] ? 'E' + b[1] : code(b[0], b[1]));
  }

  /* What a show's episodes have in common, in words. */
  function aboutShow(show, bulk) {
    var eps = show.eps;
    var why = whyOf(eps[0]);
    if (eps.some(function (x) { return whyOf(x) !== why; })) {
      why = eps.every(held) ? 'Other episodes have the same numbers.' : 'The numbers are in doubt for different reasons.';
    }
    var by = eps.every(offered) && eps.every(function (x) {
      return x.source_season === x.season_number && x.source_episode - x.episode_number === eps[0].source_episode - eps[0].episode_number;
    }) ? eps[0].source_episode - eps[0].episode_number : 0;
    if (by && NUMBERED.indexOf(why) !== -1) {
      var n = Math.abs(by);
      why = 'The episode guide counts ' + (eps.length > 1 ? 'these ' : 'it ') +
        (n === 1 ? 'one' : n === 2 ? 'two' : n) + (by > 0 ? ' later.' : ' earlier.');
    }
    if (bulk) {
      var a = eps[0];
      var z = eps[eps.length - 1];
      why += ' Yours are ' + span([a.season_number, a.episode_number], [z.season_number, z.episode_number]) +
        ', the guide’s ' + span([a.source_season, a.source_episode], [z.source_season, z.source_episode]) + '.';
    }
    if (eps.some(offered)) why += ' Files keep their names.';
    return why;
  }

  F.listWaiting = function (v, failed) {
    return '<div class="setg-block">' + F.head(v) + (failed
      ? '<div class="setg-card"><div class="tv-empty"><b>These didn’t load.</b><button type="button" class="setg-retry" data-again>Try again</button></div></div>'
      : '<div class="yo-group" aria-busy="true">' + [120, 90, 150].map(function (width) {
        return '<div class="yo-row stx-skel"><span class="skel yo-row__ico"></span><span class="yo-row__label">' +
          '<span class="skel skel--line" style="width:' + width + 'px"></span></span></div>';
      }).join('') + '</div><span class="sr-only" role="status">Loading</span>') + '</div>';
  };

  /* A letter tile stands in for a title's poster: no picture is read for these lists. */
  F.poster = function (title) {
    var core = window.MMWatch && window.MMWatch.core;
    return '<span class="stxl-poster" data-tint="' + (core ? core.tint(title) : 0) + '" aria-hidden="true">' +
      F.esc(String(title).replace(/^The /, '').charAt(0)) + '</span>';
  };

  function cardHtml(show, bulk, open) {
    var n = show.eps.length;
    var about = aboutShow(show, bulk);
    var tag = many ? 'button type="button" aria-expanded="' + open + '"' : 'div';
    var hd = '<' + tag + ' class="stxl-show__hd">' + F.poster(show.title) + '<span class="stxl-show__t"><b>' + F.esc(show.title) +
      '</b><small>' + (many ? F.plural(n, 'episode') : about) + '</small></span>' +
      (many ? F.ico('i-chevron-down') + '</button>' : '</div>');
    var all = bulk ? '<div class="stxl-ep stxl-ep--all"><span class="stxl-ep__n">All ' + n + '</span>' +
      F.seg('all', [['keep', 'Keep yours'], ['src', 'Use the guide’s']], chosenForAll(show), 'All ' + n + ' episodes') + '</div>' : '';
    return '<div class="setg-card stxl-show" data-show="' + show.id + '">' + hd + F.foldHtml(
      (many ? '<p class="stxl-facts">' + about + '</p>' : '') + all +
      F.foldHtml('<ul class="stxl-eps"></ul>', !bulk || unfolded.has(show.id), 'data-each') +
      '<div class="stxl-ft"></div>', open, 'data-body') + '</div>';
  }

  function card(show) {
    var bulk = show.eps.length > 1 && show.eps.every(offered);
    var mixed = show.eps.some(function (x) { return whyOf(x) !== whyOf(show.eps[0]); });
    var open = !many || opened.has(show.id) || errors.has('show-' + show.id);
    var el = make(cardHtml(show, bulk, open));
    var body = el.querySelector('[data-body]');
    var each = el.querySelector('[data-each]');
    var ul = el.querySelector('ul');
    var ft = el.querySelector('.stxl-ft');
    var hd = el.querySelector('.stxl-show__hd');
    var all = el.querySelector('[data-seg="all"]');
    var rows = new Map();

    function shut() { return each.classList.contains('is-shut'); }

    function together() {
      if (all) F.setSeg(all, chosenForAll(show));
    }

    function fill() {
      show.eps.slice(rows.size, rows.size + PAGE).forEach(function (x) {
        var row = line(x, mixed, together);
        rows.set(x.episode_id, row);
        ul.appendChild(row);
      });
      foot();
    }

    function foot() {
      var left = show.eps.length - rows.size;
      var more = shut() ? '<button type="button" class="btn btn--ghost" data-one>One by one</button>'
        : left && rows.size ? '<button type="button" class="btn btn--ghost" data-more>Show ' + Math.min(PAGE, left) + ' more</button>' : '';
      var err = errors.get('show-' + show.id);
      ft.innerHTML = (err ? '<p class="stxl-err" role="alert">' + F.esc(err) + '</p>' : '') + more +
        '<button type="button" class="btn btn--primary" data-done>Done</button>';
    }

    function unfold() {
      unfolded.add(show.id);
      F.fold(each, true);
      if (!rows.size) fill();
      else foot();
    }

    function focusRow(x) {
      var on = rows.get(x.episode_id).querySelector('.aio-seg-b[tabindex="0"]');
      if (on) on.focus({ preventScroll: true });
    }

    function openCard(open) {
      if (open) opened.add(show.id);
      else opened.delete(show.id);
      hd.setAttribute('aria-expanded', String(open));
      F.fold(body, open);
      if (open && !bulk && !rows.size) fill();
    }

    /* Says *message* on the episode's row, opening what hides it. */
    function say(x, message) {
      errors.set(x.episode_id, message);
      if (many) openCard(true);
      if (shut()) unfold();
      while (!rows.has(x.episode_id)) fill();
      var row = rows.get(x.episode_id);
      var err = row.querySelector('.stxl-err');
      err.textContent = message;
      err.hidden = false;
      var still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      row.scrollIntoView({ block: 'nearest', behavior: still ? 'auto' : 'smooth' });
      if (chosen(x) === 'own') {
        var input = row.querySelectorAll('input')[1];
        input.setAttribute('aria-invalid', 'true');
        input.focus({ preventScroll: true });
      } else {
        focusRow(x);
      }
    }

    function done(button) {
      if (busy.has(show.id)) return;
      errors.delete('show-' + show.id);
      var no = clash(show);
      if (no) { say(no[0], no[1]); return; }
      var payload = [{ series_id: show.id, answers: show.eps.map(answerOf) }];
      var changed = show.eps.filter(moved).length;
      var ids = show.eps.map(function (x) { return x.episode_id; });
      var refused = wait(button);
      busy.add(show.id);
      MM.api.post(SETTLE, { check: true, shows: payload }).then(function (got) {
        busy.delete(show.id);
        if (got.left.length) {
          refused();
          got.left.forEach(function (left) {
            var x = show.eps.filter(function (e) { return e.episode_id === left.episode_id; })[0];
            if (x) say(x, taking(left));
          });
          return;
        }
        send(show.title + ': ' + (changed ? F.plural(changed, 'number') + ' changed' : 'numbers kept'), payload, ids);
        away(show.id);
      }, function (err) {
        busy.delete(show.id);
        refused();
        errors.set('show-' + show.id, wordsOf(err, 'Press Done again.'));
        foot();
        ft.scrollIntoView({ block: 'nearest' });
      });
    }

    if (all) {
      F.wireSeg(all, function (pick) {
        show.eps.forEach(function (x) {
          choice.set(x.episode_id, pick);
          errors.delete(x.episode_id);
        });
        rows.forEach(function (row) {
          F.setSeg(row.querySelector('[data-seg="ep"]'), pick);
          F.fold(row.querySelector('[data-own]'), false);
          row.querySelector('.stxl-err').hidden = true;
        });
      });
    }
    el.addEventListener('click', function (e) {
      if (e.target.closest('[data-done]')) done(e.target.closest('[data-done]'));
      else if (e.target.closest('[data-one]')) { unfold(); focusRow(show.eps[0]); }
      else if (e.target.closest('[data-more]')) {
        var from = rows.size;
        fill();
        focusRow(show.eps[from]);
      } else if (many && e.target.closest('.stxl-show__hd')) openCard(hd.getAttribute('aria-expanded') !== 'true');
    });

    if (bulk ? !shut() : open) fill();
    else foot();
    // A show that came back with a refusal opens on it.
    var wrong = show.eps.filter(function (x) { return errors.has(x.episode_id); })[0];
    if (wrong) {
      if (many) openCard(true);
      if (shut()) unfold();
      while (!rows.has(wrong.episode_id)) fill();
    }
    return el;
  }

  /* A button at work; the function returned puts it back. */
  function wait(button) {
    var words = button.textContent;
    button.style.minWidth = button.offsetWidth + 'px';
    button.setAttribute('aria-disabled', 'true');
    button.innerHTML = '<span class="btn-spinner"></span>Saving…';
    return function () {
      button.removeAttribute('aria-disabled');
      button.textContent = words;
    };
  }

  /* ── Files of another title ── */

  /* How many files a Replace of the question about languages is of: those of what is wanted. */
  function dubs(x) { return x.asks && x.dubbed ? x.dubbed.downloads : 0; }

  /* What is asked before that, as each file replaced is deleted; null for any other row. */
  function askFirst(x, replace) {
    var n = replace ? dubs(x) : 0;
    if (!n) return null;
    var rest = x.dubbed.files - n;
    return {
      title: 'Replace ' + F.plural(n, 'file') + ' of ' + x.series_title + '?',
      body: [
        (n === 1 ? 'A new copy is' : n + ' new copies are') + ' downloaded instead' + (x.dubbed.bytes ? ', about ' + MM.settings.rows.bytes(x.dubbed.bytes) : '') + '.',
        !rest ? '' : 'The other ' + (rest === 1 ? 'one isn’t wanted, so it stays as it is.' : rest + ' aren’t wanted, so they stay as they are.'),
        'Each file replaced is deleted once its new copy is in. Films and shows may be deleted to make room.',
        'Keep takes this back until a new copy is in. A deleted file can’t be brought back.'
      ].filter(Boolean).join(' '),
      confirmLabel: 'Replace ' + F.plural(n, 'file'),
      confirmVariant: 'danger'
    };
  }

  function fileButton(x, replace, name) {
    var busy = settling.get(keyOf(x)) === replace;
    var n = dubs(x);
    return '<button type="button" class="btn btn--' + (replace ? 'secondary' : 'ghost') + '" data-settle="' + (replace ? 'replace' : 'keep') +
      '" aria-label="' + F.esc(x.episodes > 1 ? (replace ? 'Replace the ' : 'Keep the ') + F.plural(x.episodes, 'episode') + ' of ' + name + (replace ? ' once the right ones are in' : '')
        : replace ? 'Replace the file of ' + name + ' once the right one is in' : 'Keep the file of ' + name) + '"' +
      (settling.has(keyOf(x)) ? ' aria-disabled="true"' : '') + '>' +
      (busy ? '<span class="btn-spinner"></span>Saving…' : !replace ? 'Keep' : n && x.dubbed.files > 1 ? 'Replace ' + F.plural(n, 'file') : x.episodes > 1 ? 'Replace all ' + x.episodes : 'Replace') + '</button>';
  }

  function fileName(x) { return x.film || x.episodes > 1 ? x.series_title : x.series_title + ' ' + code(x.season_number, x.episode_number); }

  function fileHtml(x) {
    var name = fileName(x);
    var err = errors.get(keyOf(x));
    return '<li class="stxl-ep stxl-file" tabindex="-1" data-file="' + keyOf(x) + '"><div class="stxl-ep__t"><span class="stxl-ep__n">' +
      F.esc(name + (x.title ? ' · ' + x.title : '')) + '</span>' + (x.which ? '<small class="stxl-ep__why">' + F.esc(x.which) + '</small>' : '') + '<small class="stxl-ep__why">' + F.esc(x.reason) + '</small></div>' +
      '<div class="stxl-file__acts">' + fileButton(x, false, name) + (x.asks && (!x.dubbed || dubs(x)) ? fileButton(x, true, name) : '') + '</div>' +
      (err ? '<p class="stxl-err" role="alert">' + F.esc(err) + '</p>' : '') + '</li>';
  }

  /* Whether the focus is on the files, or nowhere since what had it was drawn again. */
  function focused() {
    var at = document.activeElement;
    var box = view && view.body.querySelector('[data-others]');
    return !!box && (box.contains(at) || !at || at === document.body || !at.isConnected);
  }

  function lineOf(key) {
    return Array.prototype.filter.call(view.body.querySelectorAll('[data-file]'), function (li) { return li.getAttribute('data-file') === key; })[0];
  }

  /* Draws or scrolls by *change*. A button that this brings under a finger, new or from elsewhere,
     takes no press at once (core/dom.js): the second tap of a double tap answers nothing. */
  function shift(change) {
    var still = MM.dom.moving();
    change();
    still();
  }

  /* Does *place* for *el* now and for a moment after: the cards above it have a guessed height until
     they come into view, and settle under it. */
  function hold(el, place) {
    var still = MM.dom.moving();
    var frames = 20;
    (function again() {
      if (view && el.isConnected) {
        place(el);
        if (frames--) { window.requestAnimationFrame(again); return; }
      }
      still();
    })();
  }

  /* Brings *el* into view, clear of the toasts that lie over the foot of a narrow page. */
  function reveal(el) {
    var box = view.body.querySelector('[data-others]');
    if (box) box.style.paddingBottom = '';
    el.scrollIntoView({ block: 'nearest' });
    var host = document.getElementById('ui-toast-host');
    if (!host || !box) return;
    var at = el.getBoundingClientRect();
    var over = host.getBoundingClientRect();
    if (!over.height || over.left >= at.right || over.right <= at.left || over.bottom <= at.top) return;
    var by = Math.ceil(at.bottom + 8 - over.top);
    if (by <= 0) return;
    // The last ones have nothing under them to scroll by.
    box.style.paddingBottom = by + 'px';
    view.el.scrollTop += by;
  }

  /* The screen height of *el*'s top while any of it is in sight, else null. */
  function spot(el) {
    if (!el || !view) return null;
    var at = el.getBoundingClientRect();
    var box = view.el.getBoundingClientRect();
    return at.bottom > box.top && at.top < box.bottom ? at.top : null;
  }

  /* Scrolls *el* to the screen height *top*, or as near as the page reaches, but clear of the view's
     faded top and, where it fits, whole above its foot. */
  function stand(el, top) {
    hold(el, function () {
      var box = view.el.getBoundingClientRect();
      var at = el.getBoundingClientRect();
      view.el.scrollTop += at.top - Math.max(box.top + 24, Math.min(top, box.bottom - at.height - 8));
    });
  }

  /* The file to go to once *key* of *was* is answered: the next still drawn, else the one before,
     else itself. */
  function beside(was, key) {
    var keys = was.map(keyOf);
    var at = keys.indexOf(key);
    return keys.slice(at + 1).concat(keys.slice(0, at).reverse(), key).filter(lineOf)[0];
  }

  /* The card of the question about the show *series*. */
  function questionOf(series) {
    return view && Array.prototype.filter.call(view.body.querySelectorAll('[data-mix]'), function (el) {
      return el.getAttribute('data-mix').indexOf('q|' + series + '|') === 0;
    })[0];
  }

  /* With no file left to go to: the show's question, which is back, else the last card, else the
     heading. It is held in sight: one in sight now may be pushed out as the cards above it grow. */
  function land(series) {
    var all = view.body.querySelectorAll('[data-show], [data-mix]');
    var to = questionOf(series) || all[all.length - 1];
    if (!to) { focusOn(''); return; }
    // Where the person has gone on to a control inside it, that stays theirs.
    if (to.contains(document.activeElement)) return;
    to.setAttribute('tabindex', '-1');
    to.focus({ preventScroll: true });
    hold(to, reveal);
  }

  /* The focus to the file *key* itself, or to the heading: never to a button that acts, as another
     press of Enter would then answer for a file nobody chose. */
  function focusOn(key) {
    var line = lineOf(key);
    // On a narrow page the heading is the bar's.
    var h2 = view.body.querySelector('h2');
    var to = line || (window.matchMedia('(min-width: 1000px)').matches ? h2 : document.querySelector('.you__title') || h2);
    if (!to) return;
    to.focus({ preventScroll: true });
    hold(to, reveal);
  }

  /* Opened for the titles: they are at the top, however many numbers wait above them. */
  function openAtTitles() {
    var h3 = view.body.querySelector('[data-others] h3');
    if (!h3) return;
    h3.focus({ preventScroll: true });
    hold(h3, function (el) { el.scrollIntoView({ block: 'start' }); });
  }

  function filesHtml() {
    var rest = others.length - filesShown;
    return others.length ? '<p class="stxf-foot stxl-files__sub">Each stays until the right one is in.</p>' +
      '<div class="setg-card stxl-files"><ul class="stxl-eps">' + others.slice(0, filesShown).map(fileHtml).join('') + '</ul>' +
      (rest > 0 ? '<div class="stxl-ft"><button type="button" class="btn btn--ghost" data-morefiles>Show ' + Math.min(PAGE, rest) + ' more</button></div>' : '') +
      '</div>' : '';
  }

  /* What the block of files is headed. */
  function filesSay() {
    var asks = others.filter(function (x) { return x.asks; });
    var dubbed = asks.filter(function (x) { return x.dubbed; });
    if (mixed.length || asks.length > dubbed.length) return dubbed.length ? 'Files to check' : 'Files that may be another title’s';
    if (dubbed.length) return 'Files in another language';
    return moves.length ? 'File moves' : REPLACING; // short enough for a phone's bar
  }

  function anyFiles() { return !!(others.length || mixed.length || moves.length); }

  function paintFiles() {
    var box = view && view.body.querySelector('[data-others]');
    if (!box) return;
    if (!anyFiles()) {
      box.innerHTML = '';
      return;
    }
    if (!box.firstElementChild) box.innerHTML = '<div data-mixed></div><div data-filelist></div>';
    var says = filesSay();
    var head = box.querySelector('h3');
    if (says === heading) {
      if (head) head.remove();
    } else {
      if (!head) box.insertBefore(head = make('<h3 class="yo-group__head" tabindex="-1"></h3>'), box.firstChild);
      head.textContent = says;
    }
    cards.draw(box.querySelector('[data-mixed]'), mixed, moves);
    var list = box.querySelector('[data-filelist]');
    var html = filesHtml();
    if (list.stxlHtml === html) return;
    // What is drawn again keeps the focus where it was: on the same button of the same file.
    var at = list.contains(document.activeElement) ? document.activeElement : null;
    var on = at && at.closest('[data-file]');
    var key = on && on.getAttribute('data-file');
    var kind = at && at.getAttribute('data-settle');
    list.innerHTML = list.stxlHtml = html;
    if (!key) return;
    var same = Array.prototype.filter.call(list.querySelectorAll('[data-file]'), function (li) { return li.getAttribute('data-file') === key; })[0];
    var button = same && kind && same.querySelector('[data-settle="' + kind + '"]');
    if (button || same) (button || same).focus({ preventScroll: true });
  }

  /* *el*, a card or a file, and where on the screen it is. */
  function placed(el) {
    if (!el) return null;
    var name = el.hasAttribute('data-mix') ? 'data-mix' : 'data-file';
    return { name: name, key: el.getAttribute(name), top: el.getBoundingClientRect().top };
  }

  /* The file the person is on, else the first card or file still in sight. */
  function anchor() {
    var on = document.activeElement && document.activeElement.closest('[data-file]');
    if (spot(on) !== null) return placed(on);
    var top = view.el.getBoundingClientRect().top;
    return placed(Array.prototype.filter.call(view.body.querySelectorAll('[data-mix], [data-file]'), function (x) {
      return x.getBoundingClientRect().bottom > top;
    })[0]);
  }

  /* Scrolls so that what *was* placed is on the screen where it was. */
  function stay(was) {
    if (!was || !view) return;
    var el = Array.prototype.filter.call(view.body.querySelectorAll('[' + was.name + ']'), function (x) { return x.getAttribute(was.name) === was.key; })[0];
    if (el) view.el.scrollTop += el.getBoundingClientRect().top - was.top;
  }

  /* The focus to what stands where a card was, with the view left where it is. */
  function near() {
    var box = view && view.body.querySelector('[data-shows]');
    var to = view && (view.body.querySelector('[data-file]') || (box && box.children[box.children.length - 1]) || view.body.querySelector('h2'));
    if (!to) return;
    if (!to.hasAttribute('tabindex')) to.setAttribute('tabindex', '-1');
    to.focus({ preventScroll: true });
    return to;
  }

  /* Draws what has changed, with what was being looked at kept where it was. */
  function repaintFiles() {
    if (!view) return;
    shift(function () {
      // Drawn whole only where nothing at all is left: what stays is not drawn anew under a person.
      if (!view.body.querySelector('[data-others]') || (!anyFiles() && !shows().length)) { paint(); return; }
      var was = anchor();
      paintFiles();
      stay(was);
    });
  }

  /* The files as a press or a quiet read has them now. */
  function took(got) {
    reads += 1;
    others = got.others || [];
    mixed = got.shows || [];
    moves = got.moves || [];
    recount();
    repaintFiles();
    lookAgain();
  }

  /* Reads the files anew, leaving the numbers in doubt as they are. */
  function reread() {
    var mine = ++reads;
    return MM.api.get(READ).then(function (got) {
      if (mine === reads && view && list) took(got);
    }, function () {
      if (mine === reads) lookAgain();
    });
  }

  /* While files move, or a show's lengths are read, they are read again at the server's pace. */
  function lookAgain() {
    clearTimeout(again);
    var wait = moves.some(function (m) { return m.state === 'moving' || m.state === 'moving_back'; }) ? 5000
      : mixed.some(function (q) { return q.state === 'reading'; }) ? 30000 : 0;
    if (!view || !wait) return;
    again = setTimeout(MM.api.poll(function () {
      if (!view) return;
      if (document.hidden || !MM.you.shown('settings')) lookAgain();
      else reread();
    }), wait);
  }

  /* The right copy takes the file's place once it is in, or the file stays and is not asked about. */
  function settleFile(key, replace, agreed) {
    var file = others.filter(function (x) { return keyOf(x) === key; })[0];
    if (!file || settling.has(key)) return;
    var first = agreed ? null : askFirst(file, replace);
    if (first) {
      window.UIFeedback.confirm(first).then(function (yes) { if (yes && view) settleFile(key, replace, file); });
      return;
    }
    settling.set(key, replace);
    errors.delete(key);
    paintFiles();
    var was = others;
    MM.api.post('/api/engine/' + key, { replace: replace, shown: (agreed || file).shown }).catch(function (err) {
      // Dealt with already is what was asked for.
      if (err.error !== 'not_found') throw err;
      return { gone: true, reason: wordsOf(err), looked_for: false, others: others.filter(function (x) { return keyOf(x) !== key; }) };
    }).then(function (got) {
      var held = focused();
      var series = file.film ? null : file.title_id; // films and shows are numbered apart
      var question = placed(questionOf(series));
      settling.delete(key);
      reads += 1;
      others = got.others;
      recount();
      // Of a show's files, Keep on a replacement only takes that back: they are asked about again.
      var back = !replace && !file.film && !file.asks;
      window.UIFeedback.success(got.gone || (replace && !got.looked_for) ? got.reason : back ? 'Not replaced. The question is back' + (file.dubbed ? '.' : ' above.')
        : replace && dubs(file) ? F.plural(dubs(file), 'file') + ' of ' + file.series_title + ' will be replaced, ' + (dubs(file) > 1 ? 'each ' : '') + 'once its new copy is in.'
        : file.episodes > 1 ? F.plural(file.episodes, 'episode') + ' of ' + fileName(file) + (replace ? ' will be replaced, each once its right one is in.' : ' are kept.')
          : fileName(file) + (replace ? ' will be replaced once the right one is in.' : ' is kept.'));
      var to;
      // Rows go and cards are drawn anew under a finger that may still be tapping.
      shift(function () {
        if (anyFiles()) paintFiles();
        else paint();
        to = view && beside(was, key);
        if (held && view) {
          if (to) focusOn(to);
          else if (file.film || file.dubbed || questionOf(series)) land(series);
        }
      });
      lookAgain(); // the quiet read under way is dropped now
      // The show's card counts what this row answered, and with no row left it is where the person was.
      if (!file.film) reread().then(function () {
        if (to || !view) return;
        shift(function () {
          stay(question);
          if (held && focused()) land(series);
        });
      });
    }, function (err) {
      settling.delete(key);
      if (err.error === 'changed') {
        // Nothing was done: the files asked about now are drawn, with why.
        if (focused()) goTo = key;
        window.UIFeedback.error(wordsOf(err));
        read();
        return;
      }
      errors.set(key, wordsOf(err, 'Press ' + (replace ? 'Replace' : 'Keep') + ' again.'));
      shift(paintFiles);
      var line = view && lineOf(key);
      if (line) hold(line, reveal);
    });
  }

  /* ── The view ── */

  function intro(left) {
    var n = total(left);
    return n ? F.plural(n, 'episode') + ' with a number in doubt. Nothing is downloaded for ' + (n === 1 ? 'it' : 'them') + ' until you say.' : '';
  }

  /* Folds an answered show's card away. */
  function away(id) {
    var el = view && view.body.querySelector('[data-show="' + id + '"]');
    if (!el) return;
    var next = el.nextElementSibling || el.previousElementSibling;
    F.leave(el).then(function () {
      if (!view) return;
      var left = shows();
      if (!left.length) { paint(); return; }
      var sub = view.body.querySelector('.setg-block-hd .sub');
      if (sub) sub.textContent = intro(left);
      var to = next && next.querySelector('button.stxl-show__hd, .aio-seg-b[tabindex="0"]');
      if (to) to.focus({ preventScroll: true });
    });
  }

  /* Every show's numbers kept at once, but for those the server says cannot be. */
  function keepAll(button) {
    var left = shows().filter(function (show) { return !busy.has(show.id); });
    var payload = left.map(function (show) {
      return {
        series_id: show.id,
        answers: show.eps.map(function (x) { return { episode_id: x.episode_id }; })
      };
    });
    var back = wait(button);
    left.forEach(function (show) { busy.add(show.id); });
    function free() { left.forEach(function (show) { busy.delete(show.id); }); }
    MM.api.post(SETTLE, { check: true, shows: payload }).then(function (got) {
      free();
      var refused = got.left.map(function (one) { return one.episode_id; });
      var ids = [];
      payload.forEach(function (show) {
        errors.delete('show-' + show.series_id);
        show.answers = show.answers.filter(function (a) { return refused.indexOf(a.episode_id) === -1; });
        show.answers.forEach(function (a) {
          errors.delete(a.episode_id);
          ids.push(a.episode_id);
        });
      });
      got.left.forEach(function (one) { errors.set(one.episode_id, taking(one)); });
      if (ids.length) {
        send(F.plural(ids.length, 'number') + ' kept', payload.filter(function (show) { return show.answers.length; }), ids);
      }
      // To the top while the long list is still there, so the pane sees the scroll.
      if (view) view.el.scrollTop = 0;
      paint();
    }, function (err) {
      free();
      back();
      window.UIFeedback.error(wordsOf(err));
    });
  }

  function paint() {
    var v = view;
    if (!v) return;
    if (failed || !list) {
      v.body.innerHTML = F.listWaiting(v, failed);
      return;
    }
    var at = v.el.scrollTop;
    var left = shows();
    var keep = many && left.length
      ? '<div class="stxl-all"><button type="button" class="btn btn--ghost" data-all>Keep every number as it is</button></div>' : '';
    v.body.innerHTML = '<div class="setg-block">' + F.head(v, intro(left)) + (left.length || anyFiles() ? '' :
      '<div class="setg-card"><div class="tv-empty stxl-done">' + F.ico('i-circle-check') +
      '<b>All settled</b>Nothing is left to check.</div></div>') + '<div data-shows></div>' + keep + '<div data-others></div></div>';
    var into = v.body.querySelector('[data-shows]');
    left.forEach(function (show) { into.appendChild(card(show)); });
    paintFiles();
    v.el.scrollTop = at;
  }

  function read() {
    var had = sent.slice();
    reads += 1; // no quiet read begun before this one is taken after it
    failed = false;
    paint();
    MM.api.get(READ).then(function (got) {
      had.forEach(function (id) { taken.delete(id); });
      sent = sent.filter(function (id) { return had.indexOf(id) === -1; });
      list = got.episodes;
      others = got.others || [];
      mixed = got.shows || [];
      moves = got.moves || [];
      many = total(shows()) > MANY;
      recount();
      // Headed as replaced by the counts alone, which cannot tell a question or a move from that.
      if (heading === REPLACING && (mixed.length || moves.length)) {
        heading = filesSay();
        MM.you.retitle();
      }
      // Drawn anew after a press that was refused, the files take no press at once.
      if (goTo === null) paint();
      else shift(paint);
      lookAgain();
      if (goTo !== null && view) focusOn(goTo);
      goTo = null;
      if (view && view.state.titles) openAtTitles();
      if (view) view.state.titles = false;
    }, function () {
      failed = true;
      paint();
    });
  }

  F.register('doubts', {
    title: function () {
      var doubts = (F.data && F.data.doubts) || {};
      if (heading) return heading;
      if (doubts.files_to_check) return doubts.episodes ? 'To check' : 'Files to check';
      return doubts.other_files && !doubts.episodes ? REPLACING : 'Episodes to check';
    },
    draw: function (v) {
      view = v;
      heading = this.title();
      goTo = null;
      list = null;
      mixed = [];
      moves = [];
      filesShown = PAGE;
      cards = F.mixed({
        took: took,
        reread: reread,
        spot: spot,
        stand: stand,
        lost: function (still) {
          if (still) near();
          // What was answered has gone: the card by it is brought into sight, clear of the note.
          else if (v.body.querySelector('[data-file], [data-show]')) hold(near(), reveal);
          // With nothing left the heading is the place: the bar's, on a narrow page.
          else focusOn('');
        }
      });
      v.body.addEventListener('click', function (e) {
        if (e.target.closest('[data-mix]')) { cards.click(e); return; }
        var keep = e.target.closest('[data-all]');
        var one = e.target.closest('[data-settle]');
        if (keep && keep.getAttribute('aria-disabled') !== 'true') keepAll(keep);
        else if (one) settleFile(one.closest('[data-file]').getAttribute('data-file'), one.getAttribute('data-settle') === 'replace');
        else if (e.target.closest('[data-morefiles]')) {
          var first = others[filesShown];
          filesShown += PAGE;
          shift(function () {
            paintFiles();
            focusOn(keyOf(first));
          });
        } else if (e.target.closest('[data-again]')) read();
      });
      read();
    },
    // The rules' draft is not shown here, so nothing of it redraws these.
    redraw: function () {},
    gone: function () {
      view = null;
      heading = '';
      clearTimeout(again);
    }
  });
})();
