/* The words and numbers of one title of Downloads, for every place that shows it. *item* is one of
 * GET /api/downloads' items. Nothing here touches the page. On MM.downloads:
 *
 *   say(item, outage, setup)  {when, sub, pct, live, soft}: when it can be watched, the line under
 *                             its name, how far it is (or null), whether something is at work
 *                             with no end known, and whether *when* is only a remark
 *   holds(item)               whether an admin has to act on it, wherever the list has it
 *   why(item)                 what holds it up, where an admin has to act, else ""
 *   facts(item, outage, setup)  the sentences of its opened row, "" where there is nothing to add
 *   episodes(item)            {list: [{n, state, name, play}], note}, or null for fewer than two, or
 *                             where of several seasons one comes whole
 *   pill(item, outage, how)   {state, text, pct, live, play}: one button from Get it to Play;
 *                             with how.percent, "34% · 12 min left"
 *   outage(code, admin, asOf) {title, line, retry, link, tone} of the note over the list
 *   notes(outage, stops, admin, asOf)  those notes: what stops all downloading (*stops*, problem
 *                             codes), a note for each heading, else the outage's own
 *   gb(bytes)                 "4.4 GB"
 *   leftoverSize(item)        the same of a leftover's row, "" where none is known
 *   time(minutes)             "<1 min", "12 min", "1 h 5 min", "21 h"
 *
 * *outage* is the answer's, or "unreached" where mediaman itself does not answer and
 * "signedout" where it wants a sign-in.
 *
 * The TV app loads it too: ES5, no locale formats, and no other script of the pages.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};

  // What stands still while downloads are out of order.
  var HELD = { downloading: true, almost_ready: true, queued: true, waiting_for_space: true };
  var WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var COUNTS = ['None', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten'];
  var NO_ROOM = 'There’s no room for it yet. It goes on once there is.';
  var UNFILED = 'Can’t be filed yet';
  var PAUSED = 'Paused in NZBGet.';
  var FETCHED = 'downloaded, but NZBGet hasn’t unpacked it. Resume goes on with it.';
  var DISK_AWAY = 'The library’s disk isn’t connected. It goes on once the disk is back.';
  var TOLD = {
    none_found: 'No good copy is out there yet. mediaman keeps looking by itself.',
    none_taken: 'The copies out there don’t fit its rules.',
    anothers: 'Eight copies were, or may be, another show’s. Only one that says it’s this show is taken now, until someone looks for it again.',
    unnamed_packs: 'Only packs whose videos’ names don’t say their episodes were found.',
    no_space: NO_ROOM,
    unsure_no_space: 'A copy was found that may be another title’s, so nothing is removed to make room for it. It goes on once there is room.',
    chosen_gone: 'The copy that was chosen isn’t offered any more. mediaman keeps looking by itself.',
    chosen_over: 'The copy that was chosen can’t be used any more. mediaman keeps looking by itself.',
    daily_limit: 'The indexers are at their daily limit. It goes on after midnight UTC.',
    unavailable: 'No indexer answered.',
    client_busy: 'The download program was busy. It tries again by itself.',
    library_away: DISK_AWAY,
    unheard: 'The place that had a copy didn’t answer. mediaman asks it again by itself.',
    not_fetched: 'A copy was found but couldn’t be fetched. It tries again by itself.',
    failed: 'The last copy failed. Another is looked for when its turn comes.',
    none_better: 'The copy you have is the best there is right now.',
    another: 'Looking for another copy.',
    turn: 'It’s looked for by itself when its turn comes.',
    maybe_another: 'A copy was found that may be another title’s, so it was kept for you.',
    news_server: 'NZBGet gets nothing from its news server. This goes on by itself once the server answers.'
  };
  // Where a viewer is told other words than an admin.
  var VIEWERS = {
    none_taken: 'No good copy is out there yet.',
    anothers: 'No good copy is out there yet.',
    unnamed_packs: 'No good copy is out there yet.',
    maybe_another: 'A copy was found that may be another title’s. An admin has to look at it first.',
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
  function misfiled(item) {
    return item.told !== 'misfiled' ? '' : 'It’s here, but filed as another ' + (item.kind === 'show' ? 'show' : 'film') +
      ' by mistake, so it can’t be played until an admin puts it right.';
  }

  function known(n) { return typeof n === 'number' && isFinite(n); }
  function line() { return Array.prototype.filter.call(arguments, Boolean).join(' · '); }

  function gbs(bytes) {
    var n = bytes / 1073741824;
    return n >= 10 ? String(Math.round(n)) : n.toFixed(1).replace(/\.0$/, '');
  }
  D.gb = function (bytes) { return gbs(bytes) + ' GB'; };
  D.leftoverSize = function (item) {
    var size = gbs((item.size && item.size.total) || 0);
    return size === '0' ? '' : size + ' GB';
  };

  /* "A", "A and B", "A, B and C". */
  D.names = function (all) {
    return all.length > 1 ? all.slice(0, -1).join(', ') + ' and ' + all[all.length - 1] : all[0] || '';
  };

  /* *names*, the first of *count*, each on a line of its own: names of releases are long. */
  function lines(names, count) {
    return '\n' + (count > names.length ? names.concat('and ' + (count - names.length) + ' more') : names).join('\n');
  }

  /* What the row of old downloads says under its name. */
  function leftBehind(item) {
    var stays = (item.stays || []).reduce(function (n, s) { return n + s.count; }, 0);
    if (!stays) return 'Videos the library doesn’t have';
    return item.folders === 1 ? 'Couldn’t be removed' : stays + ' couldn’t be removed';
  }

  function removing(titles) {
    var few = titles.length > 4 ? titles.slice(0, 3).concat((titles.length - 3) + ' more') : titles;
    return 'Removing ' + D.names(few) + '.';
  }

  // What room that is made for a title waits for, and why.
  var WAITS = {
    plex: 'Waiting for Plex to answer: nothing goes while it can’t say what is being watched.',
    disk: 'Waiting for the disk to answer: nothing goes until it can be read.',
    client: 'Waiting for NZBGet to answer: nothing goes until it says what it still has to write.'
  };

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
    if (minutes < 60) return 'Next look in ' + minutes + ' min.';
    if (minutes < 1440) return 'Next look in ' + Math.round(minutes / 60) + ' h.';
    return 'Next look ' + (minutes < 10080 ? 'on ' + weekday(iso) : 'on ' + shortDay(iso)) + '.';
  }

  function seasonName(n) { return n === 0 ? 'Specials' : 'Season ' + n; }

  /* What is said of *s*, one of the several seasons of *item*. */
  D.seasonCount = function (item, s) {
    var n = s.replacing || s.arrived || s.missing;
    var episodes = n === 1 ? '1 episode' : n + ' episodes';
    if (s.replacing) return (item.copy === 'better' ? 'Better' : 'Another') + ' copy of ' + episodes;
    return episodes + (s.arrived ? ' arrived' : ' missing');
  };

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

  // Only an admin's rows stand under Needs you; a viewer's stuck one is among those on the way.
  function isStuck(item) {
    return item.state === 'needs_attention' || (item.state === 'paused' && !!item.stuck);
  }

  // A copy nobody asked for keeps its place in the background, stuck or not.
  D.holds = function (item) { return item.group === 'needs' || (item.group === 'back' && !!item.stuck); };

  function share(item) { return known(item.percent) ? item.percent : null; }

  // Until all that downloads of it is in: `minutes` is of the first of several to land, and a part
  // that stands still leaves all of it with no time.
  function ends(item) { return known(item.coming) ? item.left : item.minutes; }

  // Beside a question of a copy, what of the title comes by itself.
  function others(item) { return item.kept && known(item.coming) ? item.coming + ' on the way' : ''; }

  function sizeOf(item) {
    var size = item.size || {};
    return known(size.done) && known(size.total) ? gbs(size.done) + ' of ' + D.gb(size.total) + '.' : '';
  }

  function said(when, sub, more) {
    var out = { when: when, sub: sub, pct: null, live: false, soft: true };
    for (var key in more) out[key] = more[key];
    return out;
  }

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
    var got = some(item) || (item.fetched && !item.coming ? 'downloaded' : percent);
    if (isStuck(item)) {
      if (D.holds(item)) return said('', line(copy || kind, got, who), { pct: share(item) });
      if (misfiled(item)) return said('Can’t play yet', misfiled(item), { pct: null });
      return said('Delayed', item.stuck === 'room' ? NO_ROOM : item.stuck === 'disk' ? waitsFor(item) || DISK_AWAY
        : item.stuck === 'doubt' ? VIEWERS.maybe_another : 'An admin has to sort this one out.', { pct: share(item) });
    }
    switch (state) {
      case 'downloading': {
        // Nothing comes while the news server does not answer.
        if (item.told === 'news_server') held = true;
        var timed = !held && !unfiled && known(ends(item));
        var time = timed ? duration(ends(item)) : '';
        var next = !held && !unfiled && known(item.minutes) ? 'next in ' + duration(item.minutes) : '';
        word = held ? onHold : time || (unfiled ? UNFILED : 'Downloading');
        // Beside a question of a copy, this is not the one it asks about.
        var sub = copy ? line(item.kept ? copy + ' on its way' : copy, percent)
          : line(kind, some(item) || percent, others(item) || (known(item.coming) ? next : ''), who);
        // With a Play button where the time stands, the time moves into the line.
        if (item.play && item.kind === 'show') {
          sub = line(known(item.season) && item.season ? 'S' + item.season : kind, some(item) || (known(item.coming) ? percent : ''), next || word.toLowerCase());
        }
        return said(word, sub,
          { pct: known(item.percent) ? item.percent : null, soft: !timed || item.copy === 'better' });
      }
      case 'almost_ready':
        word = held ? onHold : unfiled ? UNFILED : 'Nearly there';
        return said(word, copy || line(kind, some(item), others(item), item.play ? word.toLowerCase() : '', who),
          { pct: known(item.percent) ? item.percent : 100, live: !held, soft: held });
      case 'waiting_for_space': {
        var room = item.room || {};
        var waits = WAITS[room.waits] || '';
        if (!held && (waits || (room.titles || []).length)) {
          return said(D.space(item), waits || removing(room.titles), { pct: known(room.share) ? room.share : null });
        }
        // With a Play button where the word stands, the word goes into the line.
        var more = item.play ? D.space(item).toLowerCase()
          : known(room.togo) ? D.gb(room.togo) + ' to go' : 'It carries on by itself';
        return said(held ? onHold : D.space(item), line(copy || kind, got, more, who),
          { pct: known(room.share) ? room.share : share(item) });
      }
      case 'queued':
        word = held ? onHold : 'Up next';
        return said(word, line(copy || kind, got, others(item), item.play ? word.toLowerCase() : '', who), { pct: share(item) });
      case 'paused':
        return said('Paused', line(kind, got, item.play ? 'paused' : '', who), { pct: share(item) });
      case 'searching':
      case 'stuck':
      case 'given_up':
        if (setup) return said('Not looking yet', setup);
        if (waitsFor(item)) return said('On hold', waitsFor(item));
        looking = item.looking || item.told === 'another' || (state === 'searching' && !item.told && item.group === 'way');
        if (looking) {
          return said('Looking', item.told === 'another' || copy ? 'Finding another copy' : line(kind, who), { live: true });
        }
        if (item.told === 'news_server') return said('On hold', line(copy || kind, who));
        if (item.told === 'failed' && state !== 'given_up') return said('Last copy failed', line(kind, who));
        if (item.told === 'turn') return said('Not looked for yet', line(kind, who));
        // Of a title that is here nothing is lacking.
        if (copy) return said('No other copy yet', line(kind, item.since ? 'since ' + since(item.since) : '', who));
        if (state === 'given_up') return said('Couldn’t find it', line(kind, 'still looks once a week', who));
        return said('Not found yet', line(kind, item.since ? 'since ' + since(item.since) : '', who));
      case 'coming': {
        var day = dayOf(item.day);
        return said(day ? shortDay(day) : 'Coming', line(kind, who));
      }
      case 'ready':
        // In place but not listed yet cannot be played.
        if (item.arriving) return said('Nearly there', line(kind, some(item), who), { pct: 100, live: true, soft: false });
        return said('Ready', line(kind, item.at ? 'arrived ' + arrived(item.at) : '', who), { soft: false });
      case 'kept':
        return said(D.leftoverSize(item), item.folders ? leftBehind(item)
          : item.leftovers ? item.leftovers + ' leftover downloads' : 'Leftover download');
      case 'tried':
        return said('', !item.told || item.told === 'none_better' ? 'No better copy found' : 'The copy you have stays');
      default:
        return said('', line(kind, who));
    }
  };

  // What kept a press from being carried out at all.
  var UNDONE = {
    plex: 'Plex didn’t answer', disk: 'the disk couldn’t be read', client: 'NZBGet didn’t answer',
    late: 'it could not be done in time'
  };

  /* Why Make room did not do all of what was asked of it. */
  function shortfall(room) {
    var gone = (room.gone || []).length;
    var kept = D.names((room.kept_back || []).map(function (one) { return one.title + ' ' + one.why; }));
    if (!gone) {
      if (UNDONE[room.said]) return 'Nothing was removed: ' + UNDONE[room.said] + '.';
      if (!kept) return 'Nothing was removed. What would have gone is no longer enough.';
      return 'Nothing was removed. ' + kept + (room.rest ? ', and the rest is not enough.' : '.');
    }
    var parts = [(COUNTS[gone] || gone) + ' went, ' + D.gb(room.freed) + '.'];
    if (kept) parts.push(kept + '.');
    if (room.need > 0) parts.push(D.gb(room.need) + ' more is needed.');
    return parts.join(' ');
  }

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

  /* What is asked of a copy that may be another title's, and what using it would do. */
  function doubtOf(item) {
    var kept = item.kept;
    var text = 'Is this ' + item.title + '? mediaman isn’t sure: ' + (kept.why || 'it may be another title’s') + '.';
    var room = ' There’s no room for it, so using it may remove titles.';
    // A release only found always waits for room, and with eviction off nothing goes by itself.
    if (kept.found) {
      return text + (kept.evicts ? room : ' There’s no room for it, so using it makes it wait. Make room then removes only the titles it lists.')
        + (kept.stops_pick ? ' Using it also stops the copy someone picked.' : '');
    }
    if (!kept.videos) return text + ' Nothing in it can be put in its place, so it can only be removed.';
    if (kept.give) text += ' ' + kept.give.show + ' has no file of it, so it can go there.';
    var ends = [kept.replaces.length ? 'replaces the copy you have' : '', kept.stops_pick ? 'stops the copy someone picked' : ''].filter(Boolean);
    return text + (kept.evicts ? room : '') + (ends.length ? ' Using it ' + ends.join(' and ') + '.' : '');
  }

  /* The button of the one answer that clears *others*. */
  D.clears = function (others) {
    return 'Remove ' + (others.downloads.length === 2 ? 'both' : 'all ' + others.downloads.length);
  };

  /* What is said of the copies one answer clears. */
  D.othersSay = function (others) {
    return others.downloads.length + ' of the copies kept for you are ' + others.show + ', which has those episodes already.';
  };

  /* The very copy a row asks about; *answered* is how many of the title's were just answered for. */
  D.copyOf = function (item, answered) {
    var kept = item.kept;
    if (!kept) return '';
    var of = answered + 1 + kept.more;
    return line(of > 1 ? 'Copy ' + (answered + 1) + ' of ' + of : '', kept.file, kept.videos > 1 ? kept.videos + ' videos' : '');
  };

  /* Whether a Stop only ends a search. */
  D.searched = function (item) {
    return item.group === 'looking' || item.group === 'coming' || item.state === 'searching' || !!(item.kept && item.kept.found);
  };

  /* What room is made for on a row that asks about a copy, as that room is not the question's. */
  D.roomFor = function (item) {
    return item.kept.pick ? 'the picked copy' : item.room_for || 'the new copy';
  };

  D.why = function (item) {
    if (!D.holds(item)) return '';
    var room = item.room || {};
    if (item.stuck === 'doubt') {
      return doubtOf(item) + (room.said ? ' Making room for ' + D.roomFor(item) + ' fell short. ' + shortfall(room) : '')
        + (item.paused ? ' ' + item.paused + ': ' + (item.fetched ? 'Another copy is ' + FETCHED : PAUSED) : '');
    }
    var disk = room.disk || 'the disk';
    var text;
    if (item.stuck === 'paused') text = !isAdmins(item) ? 'Paused in the download program.' : item.fetched ? 'It’s ' + FETCHED : PAUSED;
    else if (item.stuck !== 'room') text = item.why || 'It stopped and can’t go on by itself.';
    else if (room.said) text = shortfall(room);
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
      if (!D.holds(item)) return ['You don’t need to do anything.'];
      if (item.stuck === 'doubt') {
        return [item.kept.found ? 'It isn’t downloaded yet. If it’s not the one, mediaman looks for another copy.'
          : 'Remove deletes this download and nothing else.'];
      }
      var next = item.stuck === 'paused' ? 'It stays where it stopped until someone resumes it.'
        : item.stuck === 'other' && item.can.indexOf('another') >= 0 ? 'This copy won’t be tried again. You can allow it on the title’s page.' : '';
      return [next, sizeOf(item)];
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
        return [item.arriving ? 'It’s in place. It plays as soon as Plex lists it.' : 'Downloaded. It’s being put in its place.'];
      case 'queued':
        return outage ? [] : ['It starts when there’s a free place.'];
      case 'waiting_for_space':
        // While what was pressed waits for something, the line under the name says what.
        if ((item.room || {}).waits) return [''];
        return [item.making ? 'Older titles are being cleared. It carries on by itself.' : D.waitsWhy(item)];
      case 'paused':
        return [sizeOf(item)];
      case 'searching':
      case 'stuck':
        if (waitsFor(item)) return [waitsFor(item)];
        if (item.looking || (!item.told && item.group === 'way')) {
          if (item.told === 'another' || item.copy) return [TOLD.another];
          return [!item.told && item.group === 'way' ? 'Looking for a copy. Most are found within a few minutes.' : 'Looking for a copy.'];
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
      case 'kept':
        if (item.folders) {
          var one = item.folders === 1;
          return (item.stays || []).map(function (s) {
            return 'Couldn’t be removed, as ' + s.why + (one ? '.' : ':' + lines(s.names, s.count)) + '\n\n';
          }).concat([
            (one ? 'This download is over, but its folder holds' : 'These downloads are over, but their folders hold')
              + ' videos the library doesn’t have:' + lines(item.holds, item.folders) + '\n\n',
            'Remove deletes ' + (one ? 'this folder' : 'these folders') + ' and nothing else.'
          ]);
        }
        return [item.leftovers ? 'It wasn’t clear what these videos belong to, so they were kept for you. Removing them deletes the videos and nothing else.'
          : 'It wasn’t clear what this video belongs to, so it was kept for you. Removing it deletes the video and nothing else.'];
      case 'tried':
        return [TOLD[item.told] || TOLD.none_better];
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
    if (isStuck(item)) text = D.holds(item) ? 'Needs you' : misfiled(item) ? 'Can’t play yet' : 'Delayed';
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
    folder_slow: [FILE, 'The disks of your libraries are slow to answer.']
  };
  // Not set up yet: nothing is wrong.
  var UNSET = { no_nzbget: true, no_indexer: true, no_folders: true };

  D.notes = function (outage, stops, admin, asOf) {
    var cut = outage === 'unreached' || outage === 'signedout';
    if (cut || !stops || !stops.length) return outage ? [D.outage(outage, admin, asOf)] : [];
    // A viewer is told of no cause: only what it means for them.
    if (!admin) return [{ title: 'New titles can’t be found right now', line: 'What’s already on its way carries on.', retry: false, link: null, tone: 'bad' }];
    var out = [];
    var under = {};
    var said = {};
    for (var i = 0; i < stops.length; i++) {
      // Each indexer has its own problem: together they are one cause.
      var code = /^indexer_/.test(stops[i]) ? 'indexer' : stops[i];
      var words = STOPS[code] || [DOWNLOAD, 'mediaman says why in Settings.'];
      if (said[words[1]]) continue;
      said[words[1]] = true;
      var note = under[words[0]];
      if (note) note.line += ' ' + words[1];
      else {
        note = under[words[0]] = { title: words[0], line: words[1], retry: false, link: { href: '/settings#setg-downloading', text: 'Settings' }, tone: 'off' };
        out.push(note);
      }
      note.retry = note.retry || code === 'nzbget_down';
      if (!UNSET[code]) note.tone = 'bad';
    }
    return out;
  };

  D.outage = function (code, admin, asOf) {
    var out = function (title, text, retry, link, tone) { return { title: title, line: text, retry: !!retry, link: link || null, tone: tone || 'bad' }; };
    if (code === 'unreached') {
      var minutes = asOf ? Math.floor((Date.now() - asOf) / 60000) : 0;
      return out('Can’t reach mediaman', !asOf ? 'It tries again by itself.'
        : minutes < 1 ? 'As it was a moment ago.' : 'As it was ' + duration(minutes) + ' ago.', true, null, 'care');
    }
    if (code === 'signedout') return out('You’re signed out', 'Sign in to see downloads.', false, { href: '/login', text: 'Sign in' }, 'care');
    if (code === 'filing') {
      return out('Downloads can’t be finished', 'They still download, and are added to your library once this is put right.');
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
