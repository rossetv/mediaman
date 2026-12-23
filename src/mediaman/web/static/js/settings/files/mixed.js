/**
 * settings/files/mixed.js — a show whose files are partly another show's of the same name: one
 * question for the whole show, and the moves its first answer starts.
 *
 *   F.mixed(host) -> {draw(box, shows, moves)}
 *     host.took(answer)  what a press answered: others, shows and moves as they are now
 *     host.reread()      reads them anew; resolves once they are drawn
 *     host.lost(still)   the focus was on a card that has gone; *still*: the view stays where it is
 *     host.spot(el)      the screen height of *el*'s top while any of it is in sight, else null
 *     host.stand(el, y)  scrolls *el* to the height *y*, or as near as keeps all of it in sight
 *
 * A card is built anew only when what it says changes, so that a read made while it is looked at
 * shuts no season and takes the focus from nothing.
 */
(function () {
  'use strict';

  var F = MM.settings.files;
  var SILENT = 'mediaman didn’t answer. ';
  var MANY_SEASONS = 6;
  var LONG = 40; // a title longer than this is not said again on every season's line
  var MANY_PARTS = 3; // of a list of seasons with their episodes, which is folded past this
  var PRESSES = { close: 'Close', move_back: 'Move back', stop: 'Stop', get_missing: 'Get the missing episodes', go_on: 'Go on' };
  var ORDER = ['close', 'move_back', 'stop', 'get_missing', 'go_on'];

  function bytes(n) { return MM.settings.rows.bytes(n); }
  function about(n) { return n ? ', about ' + bytes(n) : ''; }
  function files(n) { return F.plural(n, 'file'); }
  function one(n, single, many) { return n === 1 ? single : many; }

  function make(html) {
    var box = document.createElement('div');
    box.innerHTML = html;
    return box.firstElementChild;
  }

  function other(x) { return x.other || 'another show'; }
  function capital(words) { return words.charAt(0).toUpperCase() + words.slice(1); }

  /* "from 2005" of "Harbour Lights (2005)", where the two titles' years tell them apart. */
  function short(x) {
    var mine = /\((\d{4})\)$/.exec(x.title);
    var theirs = x.other && /\((\d{4})\)$/.exec(x.other);
    var told = mine && theirs && mine[1] !== theirs[1];
    return [told ? 'from ' + mine[1] : 'of ' + x.title, told ? 'from ' + theirs[1] : 'of ' + other(x)];
  }

  /* The group's name among a season's: by its year alone where the title would fill the lines. */
  function inSeason(q, g) {
    var by = g[0] === 'ours' ? 0 : g[0] === 'theirs' ? 1 : -1;
    return by !== -1 && g[1].length > LONG && short(q)[by].indexOf('from ') === 0 ? short(q)[by] : g[1];
  }

  function headHtml(title, line) {
    return '<div class="stxl-show__hd">' + F.poster(title) + '<span class="stxl-show__t"><b>' + F.esc(title) +
      '</b><small>' + F.esc(line) + '</small></span></div>';
  }

  function button(attrs, label, kind, busy, spoken) {
    return '<button type="button" class="btn btn--' + kind + '" ' + attrs + (spoken ? ' aria-label="' + F.esc(spoken) + '"' : '') +
      (busy ? ' aria-disabled="true"' : '') + '>' + (busy === true ? '<span class="btn-spinner"></span>Saving…' : F.esc(label)) + '</button>';
  }

  /* Why the last press failed, where *error* is that of the press named *at*. */
  function errorHtml(error, at) {
    return error && (!at || error.at === at) ? '<p class="stxl-err" role="alert">' + F.esc(error.words) + '</p>' : '';
  }

  /* A fold's button and what it shows. */
  function foldOf(card, what, label, inner, open, cls) {
    var is = open.has(card + '|' + what);
    return '<button type="button" class="stxl-more' + (cls ? ' ' + cls : '') + '" data-open="' + F.esc(what) + '" data-k="o' + F.esc(what) +
      '" aria-expanded="' + is + '"><span>' + F.esc(label) + '</span>' + F.ico('i-chevron-down') + '</button>' + F.foldHtml(inner, is);
  }

  /* ── A question ── */

  /* [kind, who, how many, which] of the files of a show or of one of its seasons. */
  function groups(q, of) {
    return [
      ['ours', q.title, of.ours, of.ours_which],
      ['theirs', other(q), of.theirs, of.theirs_which],
      ['untold', 'Can’t tell which show', of.untold, of.untold_which],
      ['kept', 'Kept as they are', of.kept, ''],
      ['replacing', 'Being replaced', of.replacing, ''],
      // Asked about, or being replaced, as a third show's.
      ['elsewhere', 'About another show of this name', of.elsewhere, '']
    ].filter(function (g) { return g[2] > 0; });
  }

  function countsHtml(q) {
    return '<ul class="stxl-count">' + groups(q, q).map(function (g) {
      var away = g[0] === 'theirs' && q.other && !q.other_in_library;
      var who = g[0] === 'untold' ? 'mediaman can’t tell which show these are from' : capital(g[1]);
      return '<li><span>' + F.esc(who) + (away ? '<small>Not in your library</small>' : '') + '</span><b>' + files(g[2]) + '</b></li>';
    }).join('') + '</ul>';
  }

  /* The files of *season* that are filed under another number where a move takes them. */
  function renumbered(season) { return season.goes_in_as || []; }

  function seasonLine(q, season) {
    var of = groups(q, season);
    var say = short(q);
    var rest;
    if (of.length === 1) {
      var kind = of[0][0];
      var all = season.files === 1 ? '' : 'all ';
      if (kind === 'ours' || kind === 'theirs') rest = files(season.files) + ', ' + all + inSeason(q, of[0]);
      else if (kind === 'untold') rest = files(season.files) + ', can’t tell which show';
      else if (kind === 'kept') rest = files(season.files) + ', kept as ' + one(season.files, 'it is', 'they are');
      else rest = files(season.files) + (kind === 'replacing' ? ', being replaced' : ', about another show');
    } else {
      rest = files(season.files) + ': ' + of.map(function (g) {
        var words = { ours: say[0], theirs: say[1], untold: 'unknown', kept: 'kept', replacing: 'being replaced', elsewhere: 'about another show' }[g[0]];
        return g[2] + ' ' + words;
      }).join(', ');
    }
    return season.name + ' · ' + rest + (renumbered(season).length ? ', some get new numbers' : '');
  }

  function episodes(which) { return (/[–,]| and /.test(which) ? 'Episodes ' : 'Episode ') + which; }

  function seasonHtml(card, q, season, open) {
    var rows = groups(q, season).map(function (g) {
      return '<dt>' + F.esc(capital(inSeason(q, g))) + '</dt><dd>' + F.esc(g[3] ? episodes(g[3]) : files(g[2])) + '</dd>';
    }).join('');
    var why = season.why.map(function (w) { return '<p>' + F.esc(w.text) + '</p>'; }).join('');
    var goes = renumbered(season).map(function (file) {
      var which = episodes(file.which);
      return '<p>' + F.esc(which + (which.indexOf('Episodes ') === 0 ? ' go' : ' goes') + ' in as ' + file.as) + '</p>';
    }).join('');
    return '<li>' + foldOf(card, 's' + season.season, seasonLine(q, season), '<div class="stxl-season"><dl>' + rows + '</dl>' + goes + why + '</div>', open) + '</li>';
  }

  function seasonsHtml(card, q, open) {
    if (!q.seasons.length) return '';
    var list = '<ul class="stxl-seasons">' + q.seasons.map(function (s) { return seasonHtml(card, q, s, open); }).join('') + '</ul>';
    var numbered = q.seasons.filter(function (s) { return s.season; }).length;
    var count = F.plural(numbered, 'season') + (numbered < q.seasons.length ? ' and specials' : '');
    return q.seasons.length > MANY_SEASONS
      ? '<div class="stxl-mix__seasons">' + foldOf(card, 'seasons', 'Season by season (' + count + ')', list, open) + '</div>'
      : '<div class="stxl-mix__seasons">' + list + '</div>';
  }

  /* What an answer would do, and its button. */
  function answerHtml(label, lines, press, wrong) {
    return '<div class="setg-row stxl-ans"><div><div class="setg-row-lbl">' + F.esc(label) + '</div>' + lines.filter(Boolean).map(function (line) {
      return '<div class="setg-row-sub">' + F.esc(line) + '</div>';
    }).join('') + '</div><div>' + press + '</div>' + wrong + '</div>';
  }

  /* What of the other show's files stays all the same, and why. */
  function staysLines(move) {
    return move.stays.map(function (stay) {
      return files(stay.files) + ' ' + one(stay.files, 'stays', 'stay') + ' here: ' + stay.text;
    });
  }

  function noneHtml(q) {
    var says = ['None of them can be moved to ' + q.other + '.'].concat(q.move ? staysLines(q.move) : []);
    return '<div class="setg-row"><div>' + says.map(function (line) {
      return '<div class="setg-row-sub">' + F.esc(line) + '</div>';
    }).join('') + '</div></div>';
  }

  function moveAnswer(q, busy, error) {
    var move = q.move;
    if (!move || !move.files || !q.other) return '';
    var n = move.files;
    var lines = [
      files(n) + about(move.bytes) + '. Nothing is downloaded or deleted.',
      'You can move them back until you close the move.',
      q.seasons.some(function (s) { return renumbered(s).length; }) ? 'Some are filed there under another episode number: the seasons below say which.' : '',
      move.adds_show ? q.other + ' is added to your library. None of its other episodes is downloaded.' : '',
      !move.copies ? '' : (move.copies === n ? one(n, 'It goes', 'They go') : move.copies + ' of them go') + ' to another disk: ' +
        one(move.copies, 'it is copied and checked before it leaves', 'each is copied and checked before it leaves') + ' the first one.'
    ];
    lines = lines.concat(staysLines(move));
    if (q.untold) lines.push('The ' + one(q.untold, 'one mediaman can’t tell stays', q.untold + ' mediaman can’t tell stay') + ' here too.');
    return answerHtml('Move them to ' + q.other, lines,
      button('data-answer="move" data-k="move"', 'Move ' + files(n), 'primary', busy, 'Move ' + files(n) + ' to ' + q.other), errorHtml(error, 'move'));
  }

  /* What a replacement of *group* downloads and deletes, as the page says it before and on asking. */
  function replaceLines(q, group) {
    var down = group.downloads;
    var rest = group.files - down; // not wanted: a replacement leaves them alone
    return [
      one(down, 'A new copy', down + ' new copies') + ' of ' + q.title + one(down, ' is', ' are') + ' downloaded instead' + about(group.bytes) + '.',
      !rest ? '' : 'The other ' + one(rest, 'one isn’t wanted, so it stays as it is and is still asked about.',
        rest + ' aren’t wanted, so they stay as they are and are still asked about.'),
      (rest ? 'Each file replaced' : 'Each file here') + ' is deleted once its new copy is in.',
      q.replace.may_remove ? 'Films and shows may be deleted to make room.' : '',
      'Keep takes this back until a new copy is in. A deleted file can’t be brought back.'
    ];
  }

  /* Whose files a replacement of *of* deletes. */
  function goes(q, of) { return (of === 'theirs' ? ' of ' : ' that may be ') + other(q); }

  /* The main Replace: of the other show's files alone, and only where it would fetch something. */
  function replaceAnswer(q, busy, error) {
    var group = q.replace && q.replace.theirs;
    if (!group || !group.downloads) return '';
    return answerHtml('Replace them with ' + q.title, replaceLines(q, group),
      button('data-answer="replace" data-of="theirs" data-k="replace" data-final', 'Replace ' + files(group.downloads), 'secondary', busy), errorHtml(error, 'replace'));
  }

  function keepAnswer(q, busy, error) {
    var n = q.keep && q.keep.files;
    if (!n) return '';
    return answerHtml('Keep them as they are',
      [files(n) + ' ' + one(n, 'stays in ' + q.title + ', and you aren’t asked about it', 'stay in ' + q.title + ', and you aren’t asked about them') +
        ' again. This can’t be undone.', 'A file that comes later is asked about.'],
      button('data-answer="keep" data-of="all" data-k="keep" data-final', 'Keep ' + files(n), 'ghost', busy), errorHtml(error, 'keep'));
  }

  /* The doubtful ones on their own: no other answer replaces them. Their number is not said
     again: the counts have that of all that can't be told, which may be more. */
  function untoldHtml(q, waiting, error) {
    var group = q.replace.untold;
    if (!group.files) return '';
    var n = group.files;
    var them = one(n, 'it', 'them');
    var which = n === q.untold ? one(n, 'The file', 'The files') + ' mediaman can’t tell' : one(n, 'One', 'Some') + ' of the files mediaman can’t tell';
    var named = one(n, 'the file mediaman can’t tell', 'the files mediaman can’t tell');
    var answer = function (name, word) {
      return button('data-answer="' + name + '" data-of="untold" data-k="' + name + '-untold" data-final', word + ' ' + them, 'ghost',
        waiting(name + '-untold'), word + ' ' + them + ', ' + named);
    };
    return '<div class="stxl-untold"><p>' + F.esc(which + ' may be ' + other(q) + '. Keep can’t be undone.') + '</p><div>' +
      answer('keep', 'Keep') + (group.downloads ? answer('replace', 'Replace') : '') +
      '</div>' + errorHtml(error, 'keep-untold') + errorHtml(error, 'replace-untold') + '</div>';
  }

  function progressHtml(value, max, label) {
    return '<progress class="watch-bar dlg-bar" max="' + max + '" value="' + value + '" aria-label="' + F.esc(label) + '"></progress>';
  }

  function questionHtml(card, q, open, error, busy) {
    var body;
    if (q.state === 'reading') {
      var read = q.reading.read + ' of ' + q.reading.of + ' files read';
      body = '<div class="stxl-mix__now">' + progressHtml(q.reading.read, q.reading.of, 'Reading how long the files run') +
        '<p>' + read + '</p></div>';
    } else {
      var waiting = function (name) { return busy && (busy === name ? true : 'other'); };
      var move = moveAnswer(q, waiting('move'), error);
      var none = !move && q.other && q.theirs ? noneHtml(q) : '';
      var answers = none + move + replaceAnswer(q, waiting('replace'), error) + keepAnswer(q, waiting('keep'), error);
      body = countsHtml(q) + '<div class="stxl-mix__answers">' + answers + '</div>' +
        untoldHtml(q, waiting, error) + seasonsHtml(card, q, open);
    }
    // Where what was pressed is gone, it is said under the name.
    var lost = body.indexOf('role="alert"') === -1 ? errorHtml(error) : '';
    return headHtml(q.title, q.reason) + lost + body;
  }

  /* ── A move ── */

  function statusOf(m) {
    var there = other(m);
    var moved = files(m.moved);
    switch (m.state) {
      case 'moving': return 'Moving files to ' + there + '.';
      case 'moving_back': return 'Moving files back from ' + there + '.';
      case 'stopped': return 'Stopped. ' + m.moved + ' of ' + files(m.files) + ' ' + one(m.moved, 'is', 'are') + ' now in ' + there + ' and ' + one(m.moved, 'stays', 'stay') + ' there.';
      case 'back_stopped': return 'Stopped on the way back. ' + m.moved + ' of ' + files(m.files) + ' ' + one(m.moved, 'is', 'are') + ' back.';
      case 'moved': return m.moved ? moved + ' ' + one(m.moved, 'is', 'are') + ' now in ' + there + '.' : 'No file was moved.';
      default: return m.left ? moved + ' ' + one(m.moved, 'is', 'are') + ' back. ' + m.left + ' ' + one(m.left, 'is', 'are') + ' not.' : 'The files are back in ' + m.title + '.';
    }
  }

  /* Under *head*, the words of *files* once each, with which episodes they are of. */
  function listHtml(head, files) {
    if (!files.length) return '';
    var by = [];
    files.forEach(function (file) {
      var same = by.filter(function (g) { return g.text === file.text; })[0];
      if (!same) by.push(same = { text: file.text, which: [] });
      same.which.push(file.which);
    });
    return '<div class="stxl-left"><b>' + F.esc(head) + '</b><ul>' + by.map(function (g) {
      return '<li>' + F.esc(g.text) + '<small>' + F.esc(g.which.join('; ')) + '</small></li>';
    }).join('') + '</ul></div>';
  }

  /* What stayed where it was, what can't go yet, and what went without its subtitles. */
  function leftHtml(m) {
    var back = m.state === 'moved_back' || m.state === 'moving_back' || m.state === 'back_stopped';
    var stayed = back ? 'Not moved back' : (m.state === 'moving' ? 'Staying in ' : 'Stayed in ') + m.title;
    // A video that is over there, whose subtitles or pictures are not, is not said to be unmoved.
    function stuck(behind) { return m.stuck.filter(function (file) { return (file.reason === 'trailing') === behind; }); }
    return listHtml(stayed, m.left_files) +
      listHtml(back ? 'Moved back, not yet complete' : 'Moved, not yet complete', stuck(true)) +
      listHtml(back ? 'Can’t be moved back yet' : 'Can’t be moved yet', stuck(false)) +
      listHtml('Left behind', m.bare.map(function (which) {
        return { which: which, text: 'Their subtitles and pictures could not be moved.' };
      }));
  }

  function lacksHtml(card, m, open) {
    var lacks = m.lacks;
    if (!lacks || !lacks.episodes) return '';
    var n = lacks.episodes;
    var wanted = lacks.not_wanted;
    var rest = !wanted ? one(n, 'It is', 'They are') + ' being looked for.'
      : 'mediaman doesn’t look for ' + (wanted < n ? wanted + ' of them' : one(n, 'it', 'them')) + ' by itself.' +
        (lacks.bytes ? ' Getting ' + one(wanted, 'it', 'them') + ' downloads about ' + bytes(lacks.bytes) + '.' : '');
    var parts = lacks.which.split('; ');
    var which = '<ul class="stxl-which">' + parts.map(function (p) { return '<li>' + F.esc(p) + '</li>'; }).join('') + '</ul>';
    return '<div class="stxl-left"><p>' + F.esc(m.title) + ' now has no file for ' + F.plural(n, 'episode') + '. ' + F.esc(rest) + '</p>' +
      (parts.length > MANY_PARTS ? foldOf(card, 'lacks', 'Which episodes', which, open) : which) + '</div>';
  }

  /* What is no longer offered once the card is closed. */
  function closeNote(presses) {
    var lost = [['go_on', 'go on'], ['move_back', 'move the files back'], ['get_missing', 'get the missing episodes']]
      .filter(function (x) { return presses.indexOf(x[0]) !== -1; }).map(function (x) { return x[1]; });
    return presses.indexOf('close') !== -1 && lost.length
      ? '<p class="setg-row-sub">After Close you can’t ' + lost.join(' or ') + ' here.</p>' : '';
  }

  function moveHtml(card, m, open, error, busy) {
    var going = m.state === 'moving' || m.state === 'moving_back';
    var count = m.moved + ' of ' + m.files + (m.state === 'moving_back' ? ' back' : ' moved') + (m.left && m.state === 'moving' ? ', ' + m.left + ' ' + one(m.left, 'stays', 'stay') : '');
    // Where only stuck files are left, what is waited for is said with the file.
    var waits = m.waiting && !m.stuck.some(function (file) { return file.text === m.waiting.text; });
    var now = going ? '<div class="stxl-mix__now">' + progressHtml(m.moved, m.files, 'Files moved') + '<p>' + count + '</p>' +
      (waits ? '<p class="stxl-unread">' + F.esc(m.waiting.text) + '</p>' : '') + '</div>' : '';
    var presses = ORDER.filter(function (p) { return m.presses.indexOf(p) !== -1; }).map(function (p) {
      var kind = p === 'go_on' || p === 'get_missing' ? 'primary' : p === 'stop' ? 'secondary' : 'ghost';
      // A closed move can't be taken back.
      var final = p === 'close' ? ' data-final' : '';
      return button('data-press="' + p + '" data-k="' + p + '"' + final, PRESSES[p], kind, busy && (busy === p ? true : 'other'));
    }).join('');
    return headHtml(m.title, statusOf(m)) + now + leftHtml(m) + lacksHtml(card, m, open) +
      errorHtml(error) + (presses ? '<div class="stxl-ft">' + closeNote(m.presses) + presses + '</div>' : '');
  }

  /* ── The cards ── */

  F.mixed = function (host) {
    var open = new Set(); // folds a person opened, as '<card>|<what>'
    var errors = new Map(); // why the last press on a card failed
    var busy = new Map(); // the press of a card on its way
    var box = null;
    var lists = { shows: [], moves: [] };

    function cards() {
      return lists.moves.map(function (m) {
        return { key: 'm|' + m.id, item: m, html: moveHtml };
      }).concat(lists.shows.map(function (q) {
        return { key: 'q|' + q.series_id + '|' + q.other, item: q, html: questionHtml };
      }));
    }

    function nodeOf(key) {
      return Array.prototype.filter.call(box.children, function (el) { return el.getAttribute('data-mix') === key; })[0];
    }

    function draw(into, shows, moves) {
      box = into;
      lists = { shows: shows, moves: moves };
      var have = new Map();
      Array.prototype.forEach.call(box.children, function (el) { have.set(el.getAttribute('data-mix'), el); });
      var at = document.activeElement;
      cards().forEach(function (card, i) {
        var error = errors.get(card.key);
        var press = busy.get(card.key);
        var sig = JSON.stringify([card.item, error, press]);
        var el = have.get(card.key);
        have.delete(card.key);
        if (!el || el.stxlSig !== sig) {
          var fresh = make('<div class="setg-card stxl-mix" tabindex="-1" data-mix="' + F.esc(card.key) + '">' +
            card.html(card.key, card.item, open, error, press) + '</div>');
          fresh.stxlSig = sig;
          if (el) {
            var held = el.contains(at);
            var same = held && at.getAttribute('data-k');
            el.replaceWith(fresh);
            if (held) ((same && fresh.querySelector('[data-k="' + same + '"]')) || fresh).focus({ preventScroll: true });
          }
          el = fresh;
        }
        if (box.children[i] !== el) box.insertBefore(el, box.children[i] || null);
      });
      have.forEach(function (el) { el.remove(); });
    }

    /* What a press drew or scrolled takes no press at once, where it moved (core/dom.js). */
    function shift(change) {
      var still = MM.dom.moving();
      change();
      still();
    }

    function redraw() { if (box && box.isConnected) shift(function () { draw(box, lists.shows, lists.moves); }); }

    function seeError(key) {
      var node = box.isConnected && nodeOf(key);
      var said = node && node.querySelector('[role="alert"]');
      if (said) said.scrollIntoView({ block: 'nearest' });
    }

    /* The card of the show's latest move. */
    function moveOf(series) {
      var move = lists.moves.filter(function (m) { return m.series_id === series; })
        .sort(function (a, b) { return b.id - a.id; })[0];
      return move && nodeOf('m|' + move.id);
    }

    /* The card a press leaves, the move it began, or the one that took its place. */
    function focusAfter(key, series, index, still) {
      // With nothing left the cards' box is gone.
      if (!box.isConnected) { host.lost(still); return; }
      var to = nodeOf(key) || moveOf(series) || box.children[Math.min(index, box.children.length - 1)];
      if (to) to.focus({ preventScroll: still });
      else host.lost(still);
    }

    /* *series*: of what the card asked or moved, which a read may have taken from it since. */
    function press(card, series, name, label, url, body, said) {
      var key = card.getAttribute('data-mix');
      if (busy.has(key)) return;
      var held = card.contains(document.activeElement);
      var index = Array.prototype.indexOf.call(box.children, card);
      busy.set(key, name);
      errors.delete(key);
      redraw();
      MM.api.post(url, body).then(function (got) {
        busy.delete(key);
        // A move's card takes the question's place on screen, wherever in the list it is drawn.
        var spot = name === 'move' && box.isConnected ? host.spot(nodeOf(key)) : null;
        shift(function () {
          host.took(got);
          var begun = name === 'move' && box.isConnected && moveOf(series);
          if (begun) {
            if (held) begun.focus({ preventScroll: true });
            if (spot !== null) host.stand(begun, spot);
          } else if (held) focusAfter(key, series, index);
        });
        if (said) window.UIFeedback.success(said);
      }, function (err) {
        busy.delete(key);
        var message = MM.api.messageOf(err, SILENT + 'Press ' + label + ' again.');
        errors.set(key, { at: name, words: message });
        redraw();
        seeError(key);
        host.reread().then(function () {
          // Dealt with meanwhile: there is no card left to say it on.
          if (!box.isConnected || !nodeOf(key)) {
            errors.delete(key);
            window.UIFeedback.error(message);
            // Someone else answered first: the view stays, and the focus goes no further than it must.
            var at = document.activeElement;
            if (held && (!at || at === document.body || !at.isConnected)) focusAfter(key, series, index, true);
          } else seeError(key);
        });
      });
    }

    function nodeKey(x) { return x.id === undefined ? 'q|' + x.series_id + '|' + x.other : 'm|' + x.id; }

    function answer(card, q, button) {
      var name = button.getAttribute('data-answer');
      var of = button.getAttribute('data-of') || 'all';
      var url = '/api/engine/mixed-shows/' + q.file_id;
      var body = { answer: name, of: of, shown: q.shown };
      var send = function (said) { press(card, q.series_id, of === 'untold' ? name + '-untold' : name, button.textContent, url, body, said); };
      if (name === 'move') return send('');
      if (name === 'keep') {
        var kept = of === 'untold' ? q.replace.untold.files : q.keep.files;
        return send(files(kept) + ' of ' + q.title + ' ' + one(kept, 'is', 'are') + ' kept.');
      }
      var group = q.replace[of];
      window.UIFeedback.confirm({
        title: 'Replace ' + files(group.downloads) + goes(q, of) + '?',
        body: replaceLines(q, group).filter(Boolean).join(' '),
        confirmLabel: 'Replace ' + files(group.downloads),
        confirmVariant: 'danger'
      }).then(function (yes) {
        if (yes) send(files(group.downloads) + goes(q, of) + ' will be replaced, ' + one(group.downloads, 'once its', 'each once its') + ' new copy is in.');
      });
    }

    function move(card, m, name) {
      var send = function () { press(card, m.series_id, name, PRESSES[name], '/api/engine/show-moves/' + m.id, { press: name }, ''); };
      if (name !== 'get_missing') return send();
      var n = m.lacks.not_wanted;
      window.UIFeedback.confirm({
        title: 'Get ' + F.plural(n, 'missing episode') + ' of ' + m.title + '?',
        body: (m.lacks.bytes ? one(n, 'It is', 'They are') + ' downloaded, about ' + bytes(m.lacks.bytes) + '. ' : '') +
          'Films and shows may be deleted to make room.',
        confirmLabel: 'Get ' + F.plural(n, 'episode'),
        confirmVariant: 'danger'
      }).then(function (yes) { if (yes) send(); });
    }

    function onClick(e) {
      var card = e.target.closest('[data-mix]');
      if (!card) return;
      var fold = e.target.closest('[data-open]');
      if (fold) {
        var key = card.getAttribute('data-mix') + '|' + fold.getAttribute('data-open');
        var now = !open.has(key);
        if (now) open.add(key);
        else open.delete(key);
        fold.setAttribute('aria-expanded', String(now));
        F.fold(fold.nextElementSibling, now);
        return;
      }
      var button = e.target.closest('button');
      if (!button || button.getAttribute('aria-disabled') === 'true') return;
      var x = lists.shows.concat(lists.moves).filter(function (item) { return nodeKey(item) === card.getAttribute('data-mix'); })[0];
      if (!x) return;
      if (button.hasAttribute('data-answer')) answer(card, x, button);
      else if (button.hasAttribute('data-press')) move(card, x, button.getAttribute('data-press'));
    }

    return { draw: draw, click: onClick };
  };
})();
