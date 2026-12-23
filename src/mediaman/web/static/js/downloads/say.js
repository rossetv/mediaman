/* The words and numbers of one title of Downloads, for every place that shows it. *item* is one of
 * GET /api/downloads' items. Nothing here touches the page. On MM.downloads:
 *
 *   say(item, outage, setup)  {when, sub, pct, live, soft}: when it can be watched, the line under
 *                             its name, how far it is (or null), whether something is at work
 *                             with no end known, and whether *when* is only a remark
 *   holds(item)               whether an admin has to act on it, wherever the list has it
 *   why(item)                 what holds it up, for an admin, else ""
 *   arrival(row, outage)      {when, sub} of a row of Downloads: one time, and what it is of
 *   facts(item, outage, setup)  the sentences of its opened row, "" where there is nothing to add
 *   episodes(item)            {list: [{n, state, name, play}], note}, or null for fewer than two, or
 *                             where of several seasons one comes whole
 *   pill(item, outage, how)   {state, text, pct, live, play}: one button from Get it to Play;
 *                             with how.percent, "34% · 12 min left"
 *   outage(code, admin, asOf) {title, line, retry, link, tone} of the note over the list
 *   notes(outage, stops, admin, asOf)  those notes: what stops all downloading (*stops*, problem
 *                             codes), a note for each heading, else the outage's own
 *   gb(bytes)                 "4.4 GB"
 *   time(minutes)             "<1 min", "12 min", "1 h 5 min", "21 h"
 *
 * *outage* is the answer's, or "unreached" where mediaman itself does not answer and
 * "signedout" where it wants a sign-in.
 *
 * What a person waits for, *row* one of GET /api/downloads/strip's `rows`; the header, the home
 * row and the panel say the same of it:
 *
 *   tell(row, over)           {big, short, line, time, said, bar, still, done}: when it can be
 *                             watched (big in the panel, short elsewhere, *time* where it is a
 *                             time and *said* is it read out), one more fact, and its bar. The
 *                             panel's own state "ready" is one that finished while it was open
 *   over(chip)                {stopped, unknown, filing, quota}: what is over all of them, from
 *                             chip.outage and chip.stops; *quota* is when searches go on, or ''
 *   part(row)                 "Season 2", "3 seasons", "Specials", "" for a film
 *   ready(row)                "3 of 9 ready", "All 9 ready", ""
 *   why(row, admin)           why one that is looked for, or not out, is not here
 *   when(iso)                 "at 18:30", "tomorrow at 02:00", "on Friday"; "" for a time gone by
 *   numbers([1, 2, 3, 5])     "1–3 and 5"
 *
 * The TV app loads it too: ES5, no locale formats, and no other script of the pages.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};

  // What stands still while downloads are out of order.
  var HELD = { downloading: true, almost_ready: true, queued: true, waiting_for_space: true, paused: true };
  var WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var NO_ROOM = 'There’s no room for it yet. It goes on once there is.';
  var UNFILED = 'Can’t be filed yet';
  var DISK_AWAY = 'The library’s disk isn’t connected. It goes on once the disk is back.';
  var LATER = 'It’s looked for again by itself.';
  var TOLD = {
    none_found: 'No good copy is out there yet. mediaman keeps looking by itself.',
    none_taken: 'The copies out there don’t fit its rules.',
    anothers: 'The copies found so far were of another show. It goes on looking.',
    unnamed_packs: 'Only packs whose videos’ names don’t say their episodes were found.',
    no_space: NO_ROOM,
    unsure_no_space: 'A copy was found that may be another title’s, so nothing is removed to make room for it. It goes on once there is room.',
    chosen_gone: 'The copy that was chosen isn’t offered any more. mediaman keeps looking by itself.',
    chosen_over: 'The copy that was chosen can’t be used any more. mediaman keeps looking by itself.',
    daily_limit: 'Its searches are used up for now. It goes on by itself.',
    unavailable: 'No indexer answered.',
    client_busy: 'NZBGet isn’t ready for it yet. It goes on by itself once it is.',
    library_away: DISK_AWAY,
    unheard: 'The place that had a copy didn’t answer. mediaman asks it again by itself.',
    not_fetched: 'A copy was found but couldn’t be fetched. It tries again by itself.',
    failed: 'The last copy failed. Another is looked for when its turn comes.',
    none_better: 'The copy you have is the best there is right now.',
    another: 'Looking for another copy.',
    turn: 'It’s looked for by itself when its turn comes.',
    news_server: 'NZBGet gets nothing from its news server. This goes on by itself once the server answers.'
  };
  // Where a viewer is told other words than an admin.
  var VIEWERS = {
    none_taken: 'No good copy is out there yet.',
    anothers: 'No good copy is out there yet.',
    unnamed_packs: 'No good copy is out there yet.',
    daily_limit: LATER,
    unavailable: LATER,
    unheard: LATER,
    client_busy: LATER,
    not_fetched: LATER,
    library_away: 'An admin has to look at the library’s disk first. This one then goes on by itself.',
    news_server: 'An admin has to look at the downloads first. This one then goes on by itself.'
  };

  D.toldAs = function (word, admin) { return (!admin && VIEWERS[word]) || TOLD[word] || ''; };

  /* What is said where the library's folder is empty and waits for a yes, not for a disk; ''
   * where it does not. *item.asks* is {folder, page, unwritable}: the page an admin says it on,
   * '' to a viewer. */
  function waitsFor(item) {
    var asks = item.asks;
    if (!asks) return '';
    if (asks.page && asks.unwritable) return 'mediaman can’t write to the ' + asks.folder + ' folder. Check its permissions.';
    return 'The ' + asks.folder + ' folder is empty. ' + (asks.page ? 'Say whether its disk is connected.' : 'It waits for an admin.');
  }

  /* Said to a viewer of a title that is here, but that Plex has under another; as on the title's page. */
  function misfiled(item) { return item.told !== 'misfiled' ? '' : 'It’s here, but it can’t be played just now.'; }

  function known(n) { return typeof n === 'number' && isFinite(n); }
  function line() { return Array.prototype.filter.call(arguments, Boolean).join(' · '); }

  function gbs(bytes) {
    var n = bytes / 1073741824;
    return n >= 10 ? String(Math.round(n)) : n.toFixed(1).replace(/\.0$/, '');
  }
  D.gb = function (bytes) { return gbs(bytes) + ' GB'; };
  function duration(minutes) {
    if (minutes < 1) return '<1 min';
    if (minutes >= 600) return Math.round(minutes / 60) + ' h';
    var n = minutes < 60 ? Math.round(minutes) : Math.round(minutes / 5) * 5;
    return n < 60 ? n + ' min' : Math.floor(n / 60) + ' h' + (n % 60 ? ' ' + n % 60 + ' min' : '');
  }
  D.time = duration;

  function two(n) { return n < 10 ? '0' + n : String(n); }
  function clock(date) { var d = new Date(date); return two(d.getHours()) + ':' + two(d.getMinutes()); }
  function weekday(date) { return WEEKDAYS[new Date(date).getDay()]; }

  /* "10 Mar", kept on one line, with the year where it is not this one. */
  function shortDay(date) {
    var d = new Date(date);
    var year = d.getFullYear() === new Date(Date.now()).getFullYear() ? '' : ' ' + d.getFullYear();
    return d.getDate() + '\u00a0' + MONTHS[d.getMonth()].slice(0, 3) + year;
  }

  function daysAgo(iso) {
    var today = new Date(Date.now()).setHours(0, 0, 0, 0);
    return Math.round((today - new Date(iso).setHours(0, 0, 0, 0)) / 864e5);
  }

  function since(iso) {
    var days = daysAgo(iso);
    if (days <= 0) return 'today';
    if (days === 1) return 'yesterday';
    if (days < 7) return weekday(iso);
    return days < 14 ? 'last week' : shortDay(iso);
  }

  function arrived(iso) {
    var days = daysAgo(iso);
    return days <= 0 ? clock(iso) : days === 1 ? 'yesterday' : weekday(iso);
  }

  /* A calendar day, "2026-03-10", as that day here. */
  function dayOf(text) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text || '');
    return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null;
  }

  function nextLook(iso) {
    var minutes = Math.round((new Date(iso) - Date.now()) / 60000);
    if (!(minutes > 0)) return '';
    if (minutes < 1440) return 'Looks again at ' + clock(iso) + '.';
    return 'Looks again ' + (minutes < 10080 ? 'on ' + weekday(iso) : 'on ' + shortDay(iso)) + '.';
  }

  function seasonName(n) { return n === 0 ? 'Specials' : 'Season ' + n; }

  function lead(item) {
    if (item.kind !== 'show') return 'Film';
    // Where several come one after another, how far they are is not how far the one left is.
    if (known(item.season)) return seasonName(item.season) + (known(item.episode) && !known(item.coming) ? ', episode ' + item.episode : '');
    var seasons = item.seasons || [];
    return seasons.length > 1 ? seasons.length + ' seasons' : seasons.length ? seasonName(seasons[0].n) : 'Show';
  }

  /* "for mia", the others who asked: an admin's answer alone names them. */
  function askers(item) {
    var names = item.who || [];
    if (item.mine || !names.length) return '';
    return 'for ' + (names.length > 2 ? names[0] + ' and ' + (names.length - 1) + ' others' : names.join(' and '));
  }

  // Of several seasons no one is named, and `ready`, `of` and `episodes` are of the first to land alone.
  function several(item) { return item.kind === 'show' && !known(item.season); }

  function some(item) {
    return !several(item) && item.of > 1 && item.ready > 0 && item.ready < item.of ? item.ready + ' of ' + item.of + ' ready' : '';
  }

  function isStuck(item) {
    return item.state === 'needs_attention';
  }

  // A copy nobody asked for keeps its place in the background, stuck or not.
  D.holds = function (item) { return item.group === 'needs' || (item.group === 'back' && !!item.stuck); };

  function share(item) { return known(item.percent) ? item.percent : null; }

  // Until all that downloads of it is in: `minutes` is of the first of several to land, and a part
  // that stands still leaves all of it with no time.
  function ends(item) { return known(item.coming) ? item.left : item.minutes; }

  function sizeOf(item) {
    var size = item.size || {};
    return known(size.done) && known(size.total) ? gbs(size.done) + ' of ' + D.gb(size.total) + '.' : '';
  }

  function said(when, sub, more) {
    var out = { when: when, sub: sub, pct: null, live: false, soft: true };
    for (var key in more) out[key] = more[key];
    return out;
  }

  /* Which episodes of one season come, as [season, number] in their order: "S3 E1", "S3 E1–4", or
     "S3, 4 episodes" where they are no run. */
  function numbered(season, episodes) {
    var name = season === 0 ? 'Specials' : 'S' + season;
    var first = episodes[0][1], last = episodes[episodes.length - 1][1];
    if (episodes.length === 1) return name + ' E' + first;
    return last - first === episodes.length - 1 ? name + ' E' + first + '–' + last : name + ', ' + episodes.length + ' episodes';
  }

  D.arrival = function (row, outage) {
    var held = outage && outage !== 'unreached' && outage !== 'filing';
    var copy = row.copy === 'better' ? 'Better copy' : row.copy ? 'Another copy' : '';
    var of = row.kind === 'film' ? (copy ? '' : 'Film') : row.season === null ? 'Several seasons'
      : row.episodes.length ? numbered(row.season, row.episodes) : seasonName(row.season);
    return {
      when: held ? 'On hold' : row.state === 'almost_ready' ? (outage === 'filing' ? UNFILED : 'Nearly there') : row.state === 'queued' ? 'Getting it'
        : known(row.minutes) ? duration(row.minutes) + ' left' : 'Downloading',
      sub: line(copy, of, row.percent > 0 && row.percent < 100 ? row.percent + '%' : '', askers({ who: row.who }))
    };
  };

  /* A row of what is still looked for, as GET /api/downloads/strip gives it: `when`, the one line of
     how that stands, and what it is of. */
  D.looked = function (row, outage, setup, admin) {
    var stopped = outage && outage !== 'filing' && outage !== 'unreached' && outage !== 'client' && outage !== 'paused' &&
      outage !== 'waiting' && outage !== 'news_server';
    var names = row.seasons.map(seasonName);
    var word = row.looking ? (row.told === 'another' ? 'Looking for another copy' : 'Looking for a copy')
      : row.sought ? 'Not available yet' : 'Looking for a copy';
    var next = row.looking || !row.next_look ? '' : nextLook(row.next_look);
    var told = row.told;
    return {
      when: setup ? 'Not looking yet. ' + setup
        : waitsFor(row) ? waitsFor(row)
        : stopped ? 'On hold'
        : told === 'no_space' || told === 'unsure_no_space' ? NO_ROOM
        : told === 'news_server' || told === 'library_away' || (told === 'anothers' && admin && !row.looking) ? D.toldAs(told, admin) + (told === 'anothers' && next ? ' ' + next : '')
        : next ? word + '. ' + next : word,
      sub: line(row.kind === 'film' ? 'Film' : names.length > 3 ? names.length + ' seasons' : names.join(', ') || 'Show',
        row.since ? 'since ' + since(row.since) : '', askers({ who: row.who }))
    };
  };

  /* "Searches are used up until 00:00", by an answer's *stops*; '' where they are not. */
  D.usedUp = function (stops) {
    var stop = (stops || []).filter(function (s) { return /^used_up/.test(s); })[0];
    var note = stop && usedUp(stop, true);
    return note ? note.title : '';
  };

  /* What a wait for room is called: "Making room" only while titles are going for it. */
  D.space = function (x) { return x.making ? 'Making room' : 'Waiting for space'; };

  D.say = function (item, outage, setup) {
    var state = item.state;
    var who = askers(item);
    var kind = lead(item);
    var word;
    // Where only the filing stopped, downloads are fetched as ever.
    var unfiled = outage === 'filing';
    var held = !!outage && !unfiled && HELD[state] === true;
    var onHold = outage === 'unreached' || outage === 'signedout' ? '' : 'On hold';
    var copy = item.copy === 'better' ? 'Better copy' : item.copy === 'another' ? 'Another copy' : '';
    var percent = known(item.percent) ? Math.floor(item.percent) + '%' : '';
    var looking;

    // How far one that stands still had got.
    var got = some(item) || percent;
    if (isStuck(item)) {
      if (D.holds(item)) return said('', line(copy || kind, got, who), { pct: share(item) });
      if (misfiled(item)) return said('Can’t play yet', misfiled(item), { pct: null });
      if (item.stuck === 'room') return said(D.space(item), NO_ROOM, { pct: share(item) });
      if (item.stuck === 'disk') return said('On hold', waitsFor(item) || DISK_AWAY, { pct: share(item) });
      // Held for a reason of its own, it is tried again, and then another copy is taken.
      return said('Getting it', 'It carries on by itself.', { pct: null });
    }
    switch (state) {
      case 'downloading': {
        // Nothing comes while the news server does not answer.
        if (item.told === 'news_server') held = true;
        var timed = !held && !unfiled && known(ends(item));
        var time = timed ? duration(ends(item)) : '';
        var next = !held && !unfiled && known(item.minutes) ? 'next in ' + duration(item.minutes) : '';
        word = held ? onHold : time || (unfiled ? UNFILED : 'Downloading');
        var sub = copy ? line(copy, percent)
          : line(kind, some(item) || percent, known(item.coming) ? next : '', who);
        // With a Play button where the time stands, the time moves into the line.
        if (item.play && item.kind === 'show') {
          sub = line(known(item.season) && item.season ? 'S' + item.season : kind, some(item) || (known(item.coming) ? percent : ''), next || word.toLowerCase());
        }
        return said(word, sub,
          { pct: known(item.percent) ? item.percent : null, soft: !timed || item.copy === 'better' });
      }
      case 'almost_ready':
        word = held ? onHold : unfiled ? UNFILED : 'Nearly there';
        return said(word, copy || line(kind, some(item), item.play ? word.toLowerCase() : '', who),
          { pct: known(item.percent) ? item.percent : 100, live: !held, soft: held });
      case 'waiting_for_space': {
        var room = item.room || {};
        // With a Play button where the word stands, the word goes into the line.
        var more = item.play ? D.space(item).toLowerCase()
          : known(room.togo) ? D.gb(room.togo) + ' to go' : 'It carries on by itself';
        return said(held ? onHold : D.space(item), line(copy || kind, got, more, who),
          { pct: known(room.share) ? room.share : share(item) });
      }
      // Paused, the whole queue is.
      case 'paused':
      case 'queued':
        word = held ? onHold : state === 'paused' ? 'On hold' : 'Getting it';
        return said(word, line(copy || kind, got, item.play ? word.toLowerCase() : '', who), { pct: share(item) });
      case 'searching':
      case 'stuck':
      case 'given_up':
        if (setup) return said('Not looking yet', setup);
        if (waitsFor(item)) return said('On hold', waitsFor(item));
        looking = item.looking || item.told === 'another';
        if (looking) {
          return said('Looking', item.told === 'another' || copy ? 'Finding another copy' : line(kind, who), { live: true });
        }
        if (item.told === 'news_server') return said('On hold', line(copy || kind, who));
        if (item.told === 'no_space' || item.told === 'unsure_no_space') return said(D.space(item), line(copy || kind, who));
        // Of a title that is here nothing is lacking.
        if (copy) return said('No other copy yet', line(kind, item.since ? 'since ' + since(item.since) : '', who));
        // Until a search of it has ended with nothing it is looked for, whatever put that off.
        if (!item.sought) return said('Looking', line(kind, who));
        return said('Not available yet', line(kind, item.since ? 'since ' + since(item.since) : '', who));
      case 'coming': {
        var day = dayOf(item.day);
        return said(day ? shortDay(day) : 'Coming', line(kind, who));
      }
      case 'ready':
        // In place but not listed yet cannot be played.
        if (item.arriving) return said('Nearly there', line(kind, some(item), who), { pct: 100, live: true, soft: false });
        return said('Ready', line(kind, item.at ? 'arrived ' + arrived(item.at) : '', who), { soft: false });
      default:
        return said('', line(kind, who));
    }
  };

  /* ── What a person waits for ── */

  var MOVES = { finding: true, waiting: true, getting: true, room: true, downloading: true, placing: true };

  D.over = function (chip) {
    var outage = (chip && chip.outage) || '';
    var spent = ((chip && chip.stops) || []).filter(function (s) { return /^used_up /.test(s); })[0];
    var quota = spent ? spent.slice(8) : '';
    return {
      stopped: !!outage && outage !== 'filing',
      unknown: outage === 'unreached' || outage === 'signedout',
      filing: outage === 'filing',
      quota: new Date(quota) > Date.now() ? quota : ''
    };
  };

  D.when = function (iso) {
    var at = new Date(iso);
    if (!iso || !(at > Date.now())) return '';
    // To ten minutes: a search is not made to the minute.
    var round = new Date(Math.round(at.getTime() / 600000) * 600000);
    var days = -daysAgo(round);
    if (days <= 0) return 'at ' + clock(round);
    if (days === 1) return 'tomorrow at ' + clock(round);
    return 'on ' + (days < 7 ? weekday(round) : longDay(round));
  };

  function longDay(date) {
    var d = new Date(date);
    var year = d.getFullYear() === new Date(Date.now()).getFullYear() ? '' : ' ' + d.getFullYear();
    return d.getDate() + ' ' + MONTHS[d.getMonth()] + year;
  }

  function waitedSince(iso) {
    var days = daysAgo(iso);
    return days <= 0 ? 'today' : days === 1 ? 'yesterday' : days < 7 ? weekday(iso) : longDay(iso);
  }

  D.numbers = function (a) {
    var out = [];
    for (var i = 0, j; i < a.length; i = j + 1) {
      for (j = i; a[j + 1] === a[j] + 1; j++);
      if (j - i > 1) out.push(a[i] + '–' + a[j]);
      else {
        out.push(a[i]);
        if (j > i) out.push(a[j]);
      }
    }
    return out.length > 1 ? out.slice(0, -1).join(', ') + ' and ' + out[out.length - 1] : String(out[0]);
  };

  // Of seconds, to the minute that is not yet over.
  function countdown(s) {
    if (s < 20) return 'A few seconds';
    if (s < 60) return '<1 min';
    var m = Math.ceil(s / 60);
    return s < 3600 && m < 60 ? m + ' min' : Math.floor(m / 60) + ' h ' + two(m % 60);
  }

  function aloud(s) {
    if (s < 20) return 'a few seconds';
    if (s < 60) return 'under a minute';
    var m = Math.ceil(s / 60);
    var count = function (n, unit) { return n + ' ' + unit + (n === 1 ? '' : 's'); };
    if (m < 60) return count(m, 'minute');
    return count(Math.floor(m / 60), 'hour') + (m % 60 ? ' ' + count(m % 60, 'minute') : '');
  }

  function told(big, more) {
    var out = { big: big, short: big, line: '', time: false, said: '', bar: false, still: false, done: false };
    for (var key in more) out[key] = more[key];
    return out;
  }

  function held(row) {
    var percent = Math.round(row.percent);
    return told('On hold', { line: percent > 0 ? percent + '% is here already' : 'Carries on by itself', bar: percent > 0, still: true });
  }

  D.tell = function (row, over) {
    var state = row.state;
    if (over && over.stopped && !over.unknown && MOVES[state]) return held(row);
    var percent = Math.round(row.percent);
    switch (state) {
      case 'finding': return told('Finding it…', { short: 'Finding…' });
      case 'waiting': return told('Waiting its turn', { short: 'Waiting' });
      case 'getting': return told('Getting it', { bar: percent > 0, still: true });
      case 'hold': return held(row);
      case 'room': return told('Making room', { line: known(row.room_bytes) ? D.gb(row.room_bytes) + ' still to free' : '' });
      case 'downloading': {
        var left = row.left;
        if (!known(left)) return told(percent + '%', { bar: true });
        var time = countdown(left);
        return told(time, { time: true, said: aloud(left), line: left > 100 ? 'Ready around ' + clock(Date.now() + left * 1000) : '', bar: true });
      }
      case 'placing': return told(over && over.filing ? UNFILED : 'Almost ready', { bar: true, still: !!(over && over.filing) });
      case 'ready': return told('Ready', { done: true });
      case 'later': {
        var day = dayOf(row.out);
        return told(day ? 'Out ' + longDay(day) : 'Not out yet');
      }
      default: {
        var next = D.when((over && over.quota) || row.next_look);
        return told('Still looking', { line: next ? 'Looks again ' + next : '' });
      }
    }
  };

  D.part = function (row) {
    if (row.kind !== 'show') return '';
    if (known(row.season)) return seasonName(row.season);
    var seasons = row.seasons || [];
    return seasons.length > 1 ? seasons.length + ' seasons' : seasons.length ? seasonName(seasons[0]) : '';
  };

  D.ready = function (row) {
    if (!row.ready) return '';
    return row.ready >= row.of ? 'All ' + row.ready + ' ready' : row.ready + ' of ' + row.of + ' ready';
  };

  D.why = function (row, admin) {
    // Also asked of one of the list's items, which has no press.
    if (row.press === undefined) return whyHeld(row);
    if (row.state === 'later') return 'Not out to watch at home yet. mediaman gets it when it is.';
    if (row.hand_broken && admin) return 'The copy you chose was broken, so it was thrown away. mediaman is looking for another.';
    if (!admin || !row.none) return 'mediaman keeps looking by itself.';
    return (row.none === 'rules' ? 'There are copies, but none fits your rules.' : 'Nobody offers a copy yet.') +
      (row.since ? ' Looking since ' + waitedSince(row.since) + '.' : '');
  };

  /* Why one waits for room, how much of which disk where that is told, and that it goes on. */
  D.waitsWhy = function (item) {
    var room = item.room || {};
    // A press has made its room or is at it: the disk's bytes then tell nothing.
    if (known(room.share)) return 'It carries on by itself.';
    if (!known(room.need)) return NO_ROOM;
    var disk = room.disk || 'the disk';
    var text = item.told === 'no_space' ? 'The copy found needs ' + D.gb(room.need) + ' more on ' + disk + '.'
      : (room.disk || 'The disk') + ' is full. This one needs ' + D.gb(room.need) + ' more.';
    return text + ' It goes on by itself once there is room.';
  };

  function whyHeld(item) {
    if (!D.holds(item)) return '';
    var room = item.room || {};
    var disk = room.disk || 'the disk';
    var text;
    if (item.stuck !== 'room') text = item.why || 'It stopped and can’t go on by itself.';
    else if (known(room.need)) text = D.waitsWhy(item);
    else text = 'There’s no room for it on ' + disk + '. It goes on by itself once there is room.';
    // The server's own reason names the part it is of.
    return item.part && text !== item.why ? item.part + ': ' + text : text;
  };

  // A viewer's title offers nothing but Cancel request.
  function isAdmins(item) {
    return (item.can || []).some(function (c) { return c !== 'forget'; });
  }

  function factsOf(item, outage) {
    var admin = isAdmins(item);
    if (isStuck(item)) {
      if (!D.holds(item)) return [];
      return [sizeOf(item)];
    }
    switch (item.state) {
      case 'downloading': {
        if (item.copy === 'better') return ['You can watch this one now. The better copy takes its place when it’s here.'];
        var out = [];
        var oneTime = !(item.episodes || []).some(function (e) { return e.state !== 'moving'; });
        var several = item.coming > 1;
        if (!outage && known(ends(item)) && (oneTime || known(item.coming))) {
          out.push((several ? 'All downloaded' : 'Downloaded') + ' at about ' + clock(Date.now() + ends(item) * 60000) + '.');
        }
        if (several) out.push(item.coming + ' episodes are on their way.');
        out.push(sizeOf(item));
        return out;
      }
      case 'almost_ready':
        return [item.arriving ? 'It’s in place. It plays as soon as Plex lists it.'
          : item.copy ? 'Downloaded. It takes the place of the copy you have once nobody is watching.' : 'Downloaded. It’s being put in its place.'];
      case 'queued':
        return outage ? [] : ['It starts when there’s a free place.'];
      case 'waiting_for_space':
        return [item.making ? 'Older titles are being cleared. It carries on by itself.' : D.waitsWhy(item)];
      case 'paused':
        return [sizeOf(item)];
      case 'searching':
      case 'stuck':
        if (waitsFor(item)) return [waitsFor(item)];
        if (item.looking || (!item.told && !item.sought)) {
          if (item.told === 'another' || item.copy) return [TOLD.another];
          return [!item.told && !item.sought ? 'Looking for a copy. Most are found within a few minutes.' : 'Looking for a copy.'];
        }
        return [
          (!admin && VIEWERS[item.told]) || TOLD[item.told] || TOLD.none_found,
          item.next_look ? nextLook(item.next_look) : ''
        ];
      case 'given_up':
        if (waitsFor(item)) return [waitsFor(item)];
        return ['Every copy so far failed. mediaman still looks once a week.', item.next_look ? nextLook(item.next_look) : ''];
      case 'coming': {
        var day = dayOf(item.day);
        if (!day) return [];
        return ['Expected on ' + weekday(day) + ' ' + day.getDate() + ' ' + MONTHS[day.getMonth()] + '. It’s looked for by itself from then on.'];
      }
      default:
        return [];
    }
  }

  D.facts = function (item, outage, setup) {
    // While setup is not done nothing is searched for, and say() tells why.
    var idle = setup && (item.state === 'searching' || item.state === 'stuck' || item.state === 'given_up');
    var out = idle ? [] : factsOf(item, outage);
    var who = askers(item);
    if (item.play && who) out.push('Asked for by ' + who.slice(4) + '.');
    return out.filter(Boolean).join(' ');
  };

  D.episodes = function (item) {
    var all = item.episodes || [];
    if (all.length < 2) return null;
    var moving = all.filter(function (e) { return e.state === 'moving'; });
    var ready = all.filter(function (e) { return e.state === 'ready'; });
    if (moving.length === all.length && !known(item.coming)) return several(item) ? null : { list: [], note: 'All ' + all.length + ' episodes come together.' };
    var note = '';
    if (moving.length && item.state === 'downloading' && known(item.minutes)) {
      var first = moving[0];
      note = moving.length > 1 || several(item) ? 'The next one in ' + duration(item.minutes) + '.'
        : 'Episode ' + first.n + (first.name ? ', ' + first.name + ',' : '') + ' in ' + duration(item.minutes) + '.';
    } else if (!several(item) && !moving.length && ready.length && ready.length < all.length) {
      note = ready.length + ' ready.';
    }
    return {
      list: all.map(function (e) {
        return { n: e.n, state: e.state, name: 'Episode ' + e.n + (e.name ? ', ' + e.name : ''), play: e.state === 'ready' ? e.play : null };
      }),
      note: note
    };
  };

  D.pill = function (item, outage, how) {
    if (!item) return { state: 'get', text: 'Get it', pct: null, live: false, play: null };
    var s = D.say(item, outage, item.setup);
    var there = item.state === 'ready' ? !item.arriving
      : !!item.play || (item.episodes || []).some(function (e) { return e.state === 'ready'; });
    if (there && outage !== 'unreached') return { state: 'ready', text: 'Play', pct: null, live: false, play: item.play || null };
    var text = s.when || 'Downloading';
    if (isStuck(item)) {
      text = misfiled(item) ? 'Can’t play yet' : item.stuck === 'room' ? D.space(item)
        : item.stuck === 'disk' ? 'On hold' : 'Getting it';
    }
    else if (item.state === 'downloading' && !outage && known(ends(item))) text = s.when + ' left';
    else if (item.state === 'coming' && dayOf(item.day)) text = 'Out ' + s.when;
    else if (s.when === 'Looking') text = 'Looking for a copy';
    if (how && how.percent && item.state === 'downloading' && known(item.percent)) text = Math.floor(item.percent) + '% · ' + text;
    // "ready" is the state that draws a Play button, so nothing that cannot be played answers it.
    var state = item.state !== 'ready' ? item.state : item.arriving ? 'almost_ready' : 'unreached';
    // The button fills only while something is at work: standing still, a full one would read as done.
    var stands = isStuck(item) || item.state === 'paused';
    return { state: state, text: text, pct: stands ? null : s.pct, live: s.live, play: null };
  };

  var MOVING = 'Nothing is moving';
  var DOWNLOAD = 'Nothing can download';
  var FIND = 'Nothing new can be found';
  var FILE = 'Nothing can be filed';
  // By the problem's code: what of downloading it stops, and why, as an admin is told.
  var STOPS = {
    not_started: [DOWNLOAD, 'Downloading didn’t start. Restart mediaman.'],
    no_nzbget: [DOWNLOAD, 'NZBGet isn’t connected yet.'],
    nzbget_off: [MOVING, 'NZBGet is switched off here.'],
    nzbget_down: [MOVING, 'NZBGet isn’t answering.'],
    nzbget_never: [MOVING, 'Nothing has ever answered at NZBGet’s address.'],
    nzbget_address: [MOVING, 'mediaman can’t reach NZBGet at its address.'],
    nzbget_login: [MOVING, 'NZBGet refuses the login.'],
    nzbget_password_unreadable: [MOVING, 'NZBGet’s password is needed again.'],
    nzbget_no_history: [FILE, 'NZBGet keeps no history, so nothing can be filed.'],
    nzbget_paused: [MOVING, 'NZBGet is paused.'],
    nzbget_full: [MOVING, 'The disk is full. It goes on by itself once there is room.'],
    nzbget_no_news: [MOVING, 'NZBGet has no news server yet.'],
    nzbget_news_server: [MOVING, 'NZBGet gets nothing from its news server.'],
    no_indexer: [FIND, 'No indexer is added.'],
    indexers_off: [FIND, 'No indexer is switched on.'],
    indexer: [FIND, 'No indexer works.'],
    no_folders: [FILE, 'No library folder is chosen.'],
    category_missing: [FILE, 'NZBGet has no category for your libraries.'],
    folder_unseen: [FILE, 'mediaman can’t see NZBGet’s folder.'],
    not_writable: [FILE, 'mediaman can’t write to your library folders.'],
    folder_missing: [FILE, 'A library folder is missing.'],
    library_away: [FILE, 'A library folder can’t be reached.'],
    library_empty: [FILE, 'A library folder is empty. Say whether its disk is connected.'],
    library_unwritable: [FILE, 'mediaman can’t write to a library folder. Check its permissions.'],
    folder_slow: [FILE, 'The disks of your libraries are slow to answer.'],
    cannot_file: ['Nothing can be put in the library', 'Settings says why.']
  };
  // Not set up yet: nothing is wrong.
  var UNSET = { no_nzbget: true, no_indexer: true, no_folders: true };

  // Goes on with nobody: there is nothing to press.
  var ITSELF = { nzbget_full: true };

  /* The note where no searches are left for now; null where that is over. *stop* is "used_up",
   * with the time they go on after a space, where that is known. */
  function usedUp(stop, admin) {
    var at = stop.slice(8);
    if (at && new Date(at) <= Date.now()) return null;
    var until = at ? clock(at) : '';
    return { retry: false, link: null, tone: 'care',
      title: admin ? 'Searches are used up ' + (until ? 'until ' + until : 'for now') : until ? 'Looking goes on at ' + until : 'Looking goes on by itself',
      line: admin ? 'It goes on by itself.' : '' };
  }

  D.notes = function (outage, stops, admin, asOf) {
    var cut = outage === 'unreached' || outage === 'signedout';
    if (cut || !stops || !stops.length) return outage ? [D.outage(outage, admin, asOf)] : [];
    // A viewer is told of no cause: only what it means for them.
    if (!admin && /^used_up/.test(stops[0])) return [usedUp(stops[0])].filter(Boolean);
    if (!admin) return [{ title: 'New titles can’t be found right now', line: 'What’s already on its way carries on.', retry: false, link: null, tone: 'bad' }];
    var out = [];
    var under = {};
    var said = {};
    for (var i = 0; i < stops.length; i++) {
      if (/^used_up/.test(stops[i])) {
        var spent = usedUp(stops[i], true);
        if (spent) out.push(spent);
        continue;
      }
      // Each indexer has its own problem: together they are one cause.
      var code = /^indexer_/.test(stops[i]) ? 'indexer' : stops[i];
      var words = STOPS[code] || [DOWNLOAD, 'mediaman says why in Settings.'];
      if (said[words[1]]) continue;
      said[words[1]] = true;
      var note = under[words[0]];
      if (note) note.line += ' ' + words[1];
      else {
        note = under[words[0]] = { title: words[0], line: words[1], retry: false, link: ITSELF[code] ? null : { href: '/settings#setg-downloading', text: 'Settings' }, tone: 'off' };
        out.push(note);
      }
      note.retry = note.retry || code === 'nzbget_down';
      if (ITSELF[code]) note.tone = note.tone === 'bad' ? 'bad' : 'care';
      else if (!UNSET[code]) note.tone = 'bad';
    }
    return out;
  };

  D.outage = function (code, admin, asOf) {
    var out = function (title, text, retry, link, tone) { return { title: title, line: text, retry: !!retry, link: link || null, tone: tone || 'bad' }; };
    if (code === 'unreached') {
      var away = window.MM.reach.words(asOf);
      return out(away.title, away.line, true, null, 'care');
    }
    if (code === 'signedout') return out('You’re signed out', 'Sign in to see downloads.', false, { href: '/login', text: 'Sign in' }, 'care');
    if (code === 'filing') {
      return out('Nothing new gets into the library right now', 'It goes on once that is mended.');
    }
    if (code === 'waiting') return out('Nothing is moving right now', 'You can still ask for things. They come once downloads go on.');
    if (!admin || code === 'unavailable') {
      return out('Downloads aren’t available right now', 'Nothing is lost. They go on once downloads are back.');
    }
    if (code === 'off') return out('Downloads are switched off on this server.', '');
    if (code === 'starting') return out('Starting. A moment.', '', false, null, 'care');
    if (code === 'paused') {
      return out('NZBGet is paused.', '', false, { href: '/settings#setg-downloading', text: 'Settings' });
    }
    if (code === 'client') return out('Nothing is moving', 'NZBGet isn’t answering.', true);
    if (code === 'news_server') {
      return out('Nothing is moving', 'NZBGet gets nothing from its news server.', false, { href: '/settings#setg-downloading', text: 'Settings' });
    }
    return out('Nothing is moving', 'mediaman’s downloader isn’t answering.', true);
  };
})();
