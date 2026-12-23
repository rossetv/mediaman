/**
 * setup/state.js — how far each part of setup is, from what the server says. No page and no
 * request, so the setup page and the Settings Overview both ask it.
 *
 *   MM.setup.partsOf(state, downloading, job, more)
 *     → {plex, tmdb, library, nzbget, indexer: {title, line, state, ok}, missing: [name]}
 *     state: GET /api/setup/state (an admin's); downloading: GET /api/engine/downloading or null;
 *     job: GET /api/setup/import or null; more: {libraries, tmdb}, the answers of GET
 *     /api/setup/libraries and of the stored TMDB check, once they are in, or as they were kept,
 *     with days, how old they are; and busy: ctx.busy. Until then their parts are being checked.
 *     A part's state is '', 'now', 'bad', 'ok' or 'wait' (it could not be checked); ok says it
 *     counts as connected. missing holds what still stands between this install and a first
 *     download, in the order it is needed.
 *     nzbget and indexer are null with downloading switched off.
 *   MM.setup.heading(parts, state, first) → [title, lead]; first: {phase, title} of the first title.
 *   MM.setup.next(parts, state) → the part to open next, or null.
 *   MM.setup.first(parts, state) → the part to open as the page opens: a question still open, else next.
 *   MM.setup.losses(parts, state, job) → what finishing now would really lose, a sentence each.
 */
(function () {
  'use strict';

  var MM = window.MM = window.MM || {};
  var setup = MM.setup = MM.setup || {};

  var ORDER = ['plex', 'tmdb', 'library', 'nzbget', 'indexer'];
  var COUNTS = ['No', 'One', 'Two', 'Three', 'Four', 'Five'];

  function num(n) { return Number(n || 0).toLocaleString('en-GB'); }
  function many(n, one, more) { return num(n) + ' ' + (n === 1 ? one : more); }
  function host(url) { return String(url || '').replace(/^\w+:\/\//, '').replace(/\/.*$/, ''); }

  /* What was last known, with its age once that is a day. */
  function aged(line, days) {
    return days ? line + ' · checked ' + days + (days === 1 ? ' day ago' : ' days ago') : line;
  }

  function part(title, line, state, ok) { return { title: title, line: line, state: state, ok: ok }; }

  /* A part with a fault no connecting puts right: `fix` is what the page's heading says of it. */
  function faulty(title, line, ok, fix) {
    var p = part(title, line, 'bad', ok);
    p.fix = fix;
    return p;
  }

  /* Connected as far as is known, with mediaman yet to hear how it is. */
  function unchecked(title, name) {
    var p = part(title, 'Couldn’t check ' + name + ' just now', 'wait', true);
    p.unchecked = true;
    return p;
  }

  function plex(s, more) {
    var saved = s.plex.state, read = more.libraries;
    var title = (read && read.server) || 'Plex';
    if (saved === 'none') return part('Plex', 'Your films and shows', '', false);
    if (saved === 'no_libraries') return part(title, 'Choose its libraries', '', false);
    if (saved === 'no_folders') return part(title, 'Check its libraries', '', false);
    if (read && read.error === 'plex_refused') {
      var turned = part(title, aged('Plex refused the token', read.days), 'bad', true);
      turned.refused = true;
      return turned;
    }
    if (read && read.error === 'plex_unread') return part(title, aged('Not answering at ' + host(s.plex.url), read.days), 'bad', true);
    var ask = (s.asks || [])[0];
    if (ask) return faulty(title, 'An empty folder waits for your yes', true, 'Is the disk of ' + ask.path + ' connected?');
    if (!read) return part(title, 'Checking Plex', 'now', true);
    if (read.unchecked) return unchecked(title, 'Plex');
    var on = (read.libraries || []).filter(function (l) { return l.on; });
    var lost = on.filter(function (l) { return !l.seen; })[0];
    var line = lost ? lost.name + ' has no folder yet'
      : on.map(function (l) { return l.name; }).join(', ') || host(s.plex.url);
    return part(title, aged(line, read.days), 'ok', true);
  }

  function tmdb(s, more) {
    if (!s.tmdb) return part('Titles and posters', 'From TMDB', '', false);
    var check = more.tmdb;
    if (!check) return part('Titles and posters', 'Checking TMDB', 'now', true);
    if (check.unchecked) return unchecked('Titles and posters', 'TMDB');
    if (check.ok === false) {
      /* Only a refused token is not connected: TMDB not answering passes by itself. */
      var refused = String(check.error || '').indexOf('auth_failed') === 0;
      return part('Titles and posters', aged(check.message || 'TMDB can’t be reached', check.days), 'bad', !refused);
    }
    return part('Titles and posters', aged('From TMDB', check.days), 'ok', true);
  }

  function count(job) {
    return job.total ? ', ' + num(job.done) + ' of ' + num(job.total) : '';
  }

  function library(s, job) {
    var lib = s.library, j = job && job.job, elsewhere = job && job.elsewhere;
    var ok = lib.state === 'arr' || lib.state === 'plex' || lib.state === 'empty';
    if (elsewhere && elsewhere.state !== 'done' && elsewhere.state !== 'failed') {
      return part('Your library', 'Being brought in from another sign-in', 'now', ok);
    }
    /* A scan only reads Plex's libraries; nothing is brought in by it. */
    if (j && j.kind !== 'scan') {
      var going = j.state === 'running' || j.state === 'applying';
      if (going && j.kind === 'plex') {
        return part('Your library', 'Reading it from Plex' + (j.total ? ', ' + num(j.done) + ' of ' + many(j.total, 'library', 'libraries') : ''), 'now', ok);
      }
      if (going) return part('Your library', (j.state === 'applying' ? 'Bringing it over' : 'Having a look') + count(j), 'now', ok);
      if (j.state === 'ready') return part('Your library', 'Ready to bring over', 'bad', ok);
      /* One the person stopped, or whose keys ran out, is no fault: what is saved speaks for itself. */
      var code = j.error && j.error.code;
      if (j.state === 'failed' && code !== 'cancelled' && code !== 'expired') {
        return faulty('Your library', 'It stopped. Open it to carry on', ok, 'Your library stopped partway. Open it to carry on.');
      }
    }
    if (lib.state === 'ask') {
      return lib.open ? part('Coming from another app?', 'Bring your library over', '', false)
        : part('Your library', 'Not brought over', '', false);
    }
    if (lib.state === 'reading') {
      if (!s.tmdb) return part('Your library', 'Read from Plex once TMDB is connected', '', false);
      if (!lib.unfound) return part('Your library', 'Still to be read from Plex', '', false);
      var files = many(lib.unfound, 'file', 'files');
      return faulty('Your library', files + (lib.unfound === 1 ? ' wasn’t found' : ' weren’t found'), false,
        'mediaman can’t find ' + files + ' Plex lists. Open Your library to put it right.');
    }
    if (lib.unread && (lib.state === 'plex' || lib.state === 'arr')) return part('Your library', 'A library is still to be read', '', true);
    if (lib.state === 'plex') {
      if (lib.held !== false) return part('Your library', 'Read from Plex', 'ok', true);
      var none = 'No films or shows found';
      /* Files Plex lists and mediaman cannot find are a fault; a Plex with nothing in it is not. */
      return lib.unfound ? faulty('Your library', none, true, 'mediaman found none of the films or shows Plex lists. Open Your library to see what to check.')
        : part('Your library', none, 'bad', true);
    }
    if (lib.state === 'empty') return part('Your library', 'Nothing brought in', 'ok', true);
    var p = part('Your library', 'In mediaman', 'ok', true);
    /* With nothing left to do about it, Overview gives it no row. */
    p.quiet = !(j && j.kind === 'arr') && !lib.unfound;
    return p;
  }

  /* The problems that stop something now; a 'wait' one passes by itself and only adds its words. */
  function problems(downloading, about, levels) {
    return ((downloading && downloading.problems) || []).filter(function (p) {
      return about.indexOf(p.about) > -1 && levels.indexOf(p.level) > -1;
    });
  }

  /* A part that is connected. What Downloading warns of it takes its tick on Overview, where `mark` is
     then 'bad' with `warns`, its name; or 'wait' where it passes by itself, as the line says. */
  function connected(title, line, downloading, about, waits) {
    var p = part(title, line, 'ok', true);
    var warned = problems(downloading, about, ['warn']).filter(function (x) {
      return x.code !== 'may_not_delete'; // has a row of its own
    })[0];
    if (warned) p.warns = named(warned, downloading);
    if (warned || waits) p.mark = warned ? 'bad' : 'wait';
    return p;
  }

  /* With nothing read of downloading, the state's own list of gaps is all there is to go on. */
  function unread(s, gap) { return (s.progress.missing || []).indexOf(gap) < 0; }

  /* NZBGet is not connected under these; under any other it is, and lacks something. */
  var SIGN_IN = ['nzbget_never', 'nzbget_address', 'nzbget_login', 'nzbget_password_unreadable'];

  function nzbget(s, downloading) {
    if (!downloading) {
      var there = unread(s, 'client');
      return part('Downloads', 'Through NZBGet', there ? 'ok' : '', there);
    }
    var saved = !!downloading.nzbget;
    var about = ['nzbget', 'library', 'folder'];
    var bad = problems(downloading, about, ['setup', 'stop']);
    if (!saved) return part('Downloads', 'Through NZBGet', '', false);
    /* Until NZBGet has answered, what it was last heard to fail at is not claimed and nothing is
       ticked: its row stands with the connected ones. What is known without asking it is said. */
    if (downloading.checking && downloading.nzbget.enabled !== false) {
      bad = bad.filter(function (p) { return p.about !== 'nzbget'; });
      if (!bad.length) return part('Downloads', CHECKING.nzbget, 'now', true);
    }
    var away = bad.filter(function (p) { return p.what === 'away'; })[0];
    if (away) {
      /* NZBGet is connected: the fault is a disk, named as Downloading names it. */
      var named = MM.settings.downloadingWords.problem(away, downloading).title;
      return faulty('Downloads', named, true, named + '. Open Downloads to see which.');
    }
    if (bad.length) {
      var code = bad[0].code;
      /* Folders come from Plex's libraries: NZBGet has nothing to put right yet. */
      var off = bad.filter(function (p) { return p.code === 'nzbget_off'; })[0];
      if (off) return part('Downloads', MM.settings.downloadingWords.problem(off, downloading).title, 'bad', false);
      if (bad.every(function (p) { return p.code === 'no_folders'; })) return part('Downloads', 'Waiting for Plex’s folders', '', false);
      var p = part('Downloads', code === 'nzbget_no_news' ? 'NZBGet has no news server yet'
        : code === 'nzbget_down' || code === 'nzbget_paused' ? MM.settings.downloadingWords.problem(bad[0], downloading).title
        : code === 'nzbget_never' ? 'NZBGet isn’t answering' : 'NZBGet needs a little more', 'bad', false);
      if (SIGN_IN.indexOf(code) < 0) p.lacks = MM.settings.downloadingWords.problem(bad[0], downloading).title;
      return p;
    }
    /* What mediaman sets in NZBGet by itself is no tick before it is done. */
    var going = problems(downloading, about, ['wait']).filter(function (p) {
      return p.what && (p.code === 'category_missing' || p.code === 'nzbget_renames');
    })[0];
    if (going) return part('Downloads', going.text, going.what === 'setting' ? 'now' : '', true);
    var waits = problems(downloading, about, ['wait'])[0];
    return connected('Downloads', waits ? waits.text : 'Through NZBGet', downloading, about, waits);
  }

  /* A problem as Downloading names it, and when an indexer that is not answering is tried again. */
  function named(p, downloading) {
    var words = MM.settings.downloadingWords;
    return words.problem(p, downloading).title + (p.code === 'indexer_down' && p.until ? '. Next try at ' + words.clock(p.until) : '');
  }

  function indexer(s, downloading) {
    if (!downloading) {
      var there = unread(s, 'indexer');
      return part('Somewhere to search', 'An indexer finds the files', there ? 'ok' : '', there);
    }
    var list = downloading.indexers || [];
    if (!list.length) return part('Somewhere to search', 'An indexer finds the files', '', false);
    var stop = problems(downloading, ['indexer'], ['setup', 'stop'])[0];
    if (stop) return part('Somewhere to search', named(stop, downloading), 'bad', false);
    var waits = problems(downloading, ['indexer'], ['wait'])[0];
    var names = list.length > 2 ? many(list.length, 'indexer', 'indexers') : list.map(function (x) { return x.name; }).join(' and ');
    return connected('Somewhere to search', waits ? waits.text : names, downloading, ['indexer'], waits);
  }

  /* What the row says while its part is being checked. */
  var CHECKING = { nzbget: 'Checking NZBGet', indexer: 'Trying a search' };

  setup.partsOf = function (s, downloading, job, more) {
    more = more || {};
    var off = s.mode === 'off';
    var parts = {
      plex: plex(s, more),
      tmdb: tmdb(s, more),
      library: library(s, job),
      nzbget: off ? null : nzbget(s, downloading),
      indexer: off ? null : indexer(s, downloading),
    };
    Object.keys(CHECKING).forEach(function (name) {
      var was = parts[name];
      if (was && more.busy && more.busy[name]) parts[name] = part(was.title, CHECKING[name], 'now', was.ok);
    });
    parts.missing = ['plex', 'tmdb', 'nzbget', 'indexer'].filter(function (name) {
      return parts[name] && !parts[name].ok;
    });
    return parts;
  };

  setup.heading = function (parts, s, first) {
    var n = parts.missing.length, phase = first && first.phase;
    if (n) return [(COUNTS[n] || n) + (n === 1 ? ' thing' : ' things') + ' to connect', 'Then you can ask for any film or show.'];
    var fix = parts.plex.fix || parts.library.fix || (parts.nzbget && parts.nzbget.fix);
    if (fix) return ['One thing to fix', fix];
    if (s.mode === 'off') return ['You can watch what you have', 'Downloading is switched off.'];
    if (phase === 'ready') return ['Everything works', first.title + ' is in your library.'];
    if (phase === 'none') return ['Not found yet', 'Another title may be quicker.'];
    if (phase === 'failed') return ['One thing to fix', 'Everything is connected, but the first download failed.'];
    if (phase) return ['On its way', 'You don’t have to wait here.'];
    return ['Everything is connected', s.kinds && s.kinds.length ? 'Your first title shows that it works.' : 'Open mediaman when you like.'];
  };

  setup.next = function (parts, s) {
    return ORDER.filter(function (name) {
      if (name !== 'library') return parts.missing.indexOf(name) > -1;
      var lib = parts.library;
      return lib.state !== 'now' && parts.tmdb.ok && (lib.state === 'bad' || (s.library.state === 'ask' && s.library.open));
    })[0] || null;
  };

  setup.first = function (parts, s) { return (s.asks || []).length ? 'plex' : setup.next(parts, s); };

  setup.losses = function (parts, s, job) {
    var lines = [], m = parts.missing;
    var lacks = parts.nzbget && parts.nzbget.lacks;
    var downloads = [['nzbget', 'NZBGet'], ['indexer', 'an indexer']].filter(function (x) {
      return m.indexOf(x[0]) > -1 && !(x[0] === 'nzbget' && lacks);
    });
    if (m.indexOf('plex') > -1) lines.push('mediaman has nothing to play until Plex is connected.');
    if (m.indexOf('tmdb') > -1) lines.push('Nothing new can be asked for until TMDB is connected.');
    else if (downloads.length) {
      lines.push('Nothing can be downloaded until ' + downloads.map(function (x) { return x[1]; }).join(' and ') +
        (downloads.length > 1 ? ' are' : ' is') + ' connected. Settings keeps the list.');
    }
    if (lacks) lines.push(lacks + '. Nothing new reaches your library until that is put right.');
    /* Their saved settings keep the move open afterwards, and an app already brought in is in.
       Reading Plex instead answers the question, unless a move had already brought titles. */
    var j = job && job.job;
    var unanswered = s.library.state === 'ask' && !(j && j.kind === 'plex' && j.state === 'running');
    if (s.library.open && unanswered) {
      lines.push('Bringing your library over from another app is only possible before you finish.');
    }
    if (job && job.job && job.job.state === 'ready') lines.push('What you looked at to bring over is dropped.');
    var asks = (s.asks || []).map(function (a) { return a.path; });
    if (asks.length) {
      lines.push('Nothing is downloaded into ' + asks.join(' or ') + ' until you say the disk is connected. Settings keeps the question, under Quality & Files.');
    }
    return lines;
  };
})();
