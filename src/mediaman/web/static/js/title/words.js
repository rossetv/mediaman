/* How a title and each of its seasons stand, in words, for its page, a card's preview and the
 * TV. *d* is the title's answer, *now* its `now`. What is on its way is said by
 * js/downloads/say.js. On MM.title.words:
 *
 *   stand(d, now, admin)     the one button: {mode, text, icon, pct, live, seasons, href}
 *                              mode     play, get, way, off (not to be pressed yet), none
 *                              icon     a symbol of _icons.html, or null
 *                              seasons  what a get asks for: their numbers, null for all of it
 *                              href     where play goes
 *                              listed   whether this person's Downloads have it, on way
 *   line(d, now, admin, size)
 *                            the line under it: {text, link} or null. link is
 *                            {act, text, seasons}, act: get, downloads, settings, mail, refresh
 *   season(s, admin, now, listed)
 *                            one of now.seasons: {mark, pct, text, press}; *listed* is what
 *                            the title's own answer holds of it: {episode_count, year, air_date}
 *                              mark     here, part, dl, wait, room, look, lost, off
 *                              press    {act, text} or null, act: get, keep, cancel
 *                              short    a few words of how it stands, '' where all of it is here
 *                              rest     what else is said of it there, or ''
 *                              over     the sentence over its episodes, or ''
 *   run(list, now, admin)    alike seasons folded into one row: {mark, text}
 *   episode(m, s, now)       what is said of an episode of season *s* that is not here
 *   told()                   what is said over a season nothing of which is to be had yet
 *   room(size)               what it takes and what is spare, of an admin's {low, high, spare, evicts}
 *   missing(n)               the press for the n films of a collection that are not here
 *   lost(n)                  what is said over a season of its n episodes whose files are lost
 *   gone(s)                  whether none of what one of now.seasons holds can be played just now
 *
 * The page marks *now* `lost` when mediaman has not answered for a minute, and `stalled` when
 * the downloader is still starting after it stopped asking.
 *
 * The TV app loads it too: ES5 and no DOM.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var T = window.MM.title = window.MM.title || {};
  var W = T.words = {};

  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var ICONS = { almost_ready: 'i-check', queued: 'i-download', needs_attention: 'i-download', coming: 'i-clock', searching: 'i-magnifying-glass', stuck: 'i-magnifying-glass', given_up: 'i-magnifying-glass' };
  var SEARCHED = { searching: true, stuck: true, given_up: true };
  var HELD = { downloading: true, almost_ready: true, queued: true, waiting_for_space: true };
  // A film not out yet that stands like this only waits for its day, whatever a search says.
  var AWAITED = { searching: true, stuck: true, given_up: true, coming: true, queued: true };
  // Which of several seasons on their way speaks for the show.
  var ORDER = ['almost_ready', 'downloading', 'waiting_for_space', 'paused', 'queued', 'needs_attention', 'searching', 'stuck', 'given_up', 'coming'];
  // What holds one up that goes on by itself, by what `held` answers.
  var HELD_UP = {
    disk: 'The library’s disk isn’t connected. It goes on once the disk is back.',
    news: 'The download program gets nothing just now. It goes on by itself.',
    room: 'It carries on by itself as soon as there is room.'
  };
  // A viewer is told of no disk.
  function heldUp(why, admin) { return why === 'disk' && !admin ? 'It goes on by itself once it can.' : HELD_UP[why]; }
  var NOT_YET = 'Still looking';
  // Held, and not to be played for now. No disk is named: whoever reads it may know of none.
  var CANT = 'Can’t be played right now';
  var CANT_LINE = 'This can’t be played right now. It may come back by itself';
  var MAILED = 'You’ll get an email when it’s ready.';
  // The press for what is held and its file lost.
  var AGAIN = W.again = 'Get it again';
  // Why a title the library holds has no Play, by what Plex answered.
  var PLEX_SAYS = {
    unreachable: 'Can’t reach Plex right now, so this can’t be played. Check back in a moment.',
    not_set_up: 'Plex isn’t set up yet, so this can’t be played.',
    gone: 'This is not in the library any more.'
  };

  function D() { return window.MM.downloads; }
  function known(n) { return typeof n === 'number' && isFinite(n); }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many || one + 's'); }
  function stopped(text) { return /[.!?…]$/.test(text) ? text : text + '.'; }

  /* "14 March", or "14 Mar" where *short*; with its year when that is another one, but a short
   * day to come only where it is not in the coming eleven months. */
  function day(iso, short) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
    if (!m) return '';
    var month = MONTHS[Number(m[2]) - 1];
    var now = new Date(Date.now());
    var ahead = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) - new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var near = short && ahead >= 0 ? ahead < 334 * 864e5 : Number(m[1]) === now.getFullYear();
    var year = near ? '' : ' ' + m[1];
    return Number(m[3]) + (short ? '\u00a0' + month.slice(0, 3) : ' ' + month) + year;
  }


  function nameOf(d, number) {
    var all = (d.seasons || []).concat(d.more_seasons || []);
    for (var i = 0; i < all.length; i++) {
      if (all[i].number === number && all[i].name) return all[i].name;
    }
    return number === 0 ? 'Specials' : 'Season ' + number;
  }

  /* *x*, now.item or a season's part, as say.js takes it. A part has no group: it is on its
   * way until its first search has ended. */
  function asItem(x, now) {
    var it = {};
    for (var key in x) it[key] = x[key];
    if (!it.group) it.group = SEARCHED[it.state] && it.told && !it.looking ? 'looking' : 'way';
    if (known(it.several)) it.coming = it.several; // a season's `coming` lists its episodes
    it.setup = now.setup;
    return it;
  }

  /* What *x* waits for that is neither looked for nor coming just now: room, disk, news, paused, or
   * none, where a search of it has ended with no copy to be had (`sought`); '' where it moves. */
  function held(x) {
    if (waitsForRoom(x) || x.state === 'waiting_for_space') return 'room';
    if (x.stuck === 'disk' || x.asks || x.told === 'library_away') return 'disk';
    if (x.state === 'paused') return 'paused';
    if (x.state === 'downloading') return x.told ? 'news' : '';
    if (!SEARCHED[x.state]) return '';
    if (x.told === 'news_server') return 'news';
    if (x.told === 'no_space' || x.told === 'unsure_no_space') return 'room';
    return !isLooking(x) && x.sought ? 'none' : '';
  }

  /* Of one looked for: whether it was only just asked. */
  function looked(x) { return D().word(x.wait === 'finding' ? 'finding' : 'looking'); }

  function heldText(x, why) { return why === 'room' ? D().space(x) : why === 'none' ? NOT_YET : 'On hold'; }

  /* "We'll keep looking", with the mail only where one is to come. */
  function keepLooking(now, mine) { return now.mail === 'on' && now.mailed && mine ? 'We’ll keep looking and tell you.' : 'We’ll keep looking.'; }

  /* Under a button that only says it is still looking: that none has been found of what is out. */
  function notYet(now, mine) {
    var since = now.out_since ? 'Out since ' + day(now.out_since, true) + '. ' : '';
    return since + 'No copy found yet. ' + keepLooking(now, mine);
  }

  /* "Looks again at 00:00.", of one that waits for its next search; '' where nothing says when, or
   * that time has passed. */
  function looksAgain(x) {
    var at = SEARCHED[x.state] && !isLooking(x) && x.next_look ? new Date(x.next_look) : null;
    if (!at || !(at.getTime() > Date.now())) return '';
    if (at.getTime() - Date.now() >= 864e5) return 'Looks again on ' + at.getDate() + ' ' + MONTHS[at.getMonth()] + '.';
    return 'Looks again at ' + ('0' + at.getHours()).slice(-2) + ':' + ('0' + at.getMinutes()).slice(-2) + '.';
  }

  /* Whether *x* only waits for room: it goes on by itself, and no title is going for it now. */
  function waitsForRoom(x) { return x.state === 'waiting_for_space' ? !x.making : x.stuck === 'room'; }

  /* The part of season *s*, all of which is here: a copy to take the place of a file. */
  function asCopy(s) {
    var copy = {};
    for (var key in s.part) copy[key] = s.part[key];
    copy.copy = 'another';
    copy.season = s.number;
    var some = copy.replacing || [];
    if (some.length === 1) copy.episode = some[0];
    else if (some.length < s.have) copy.some = some.length;
    return copy;
  }

  /* Whether all of season *s* is here, and what comes of it only takes the place of a file: an
   * episode may come before it is out, of a season that is all here so far. */
  function isWhole(s) {
    if (s.status !== 'held' || !s.have || !s.part) return false;
    return s.part.state === 'waiting_for_space' || waitsForRoom(s.part) || ((s.part.replacing || []).length > 0 && !(s.coming || []).length);
  }

  /* A search looks once it runs, or from a person's press: one that waits its turn, or for the
   * daily limit to start again, does not. */
  function isLooking(x) { return !!x.looking || x.told === 'another'; }

  function pill(x, now) { return D().pill(asItem(x, now), now.outage, { percent: true }); }

  /* Between downloading and being put in its place each episode passes in a moment: the season
   * told of does not change with it. */
  function rank(part) { return part.state === 'almost_ready' ? ORDER.indexOf('downloading') : ORDER.indexOf(part.state); }

  function leading(seasons) {
    var best = null;
    // One that lacks something first.
    function place(s) { return rank(s.part) + (isWhole(s) ? ORDER.length : 0); }
    for (var i = 0; i < seasons.length; i++) {
      if (seasons[i].part && (!best || place(seasons[i]) < place(best))) best = seasons[i];
    }
    return best;
  }

  /* How many episodes of season *s*, one of now.seasons, can't be played for now. */
  function awayOf(s) { return (s.away || []).length; }

  W.gone = function (s) { return !!s && awayOf(s) > 0 && awayOf(s) >= (s.have || 0); };

  /* The season whose episode Play would start, where that one can't be played for now; or null. */
  function nextAway(d, now) {
    if (d.kind !== 'show' || !d.in_library) return null;
    // Play names its episode, "Play S1 · E2"; with no Play, the first season that has any.
    var next = d.play && /S(\d+)\D+E(\d+)/.exec(d.play.label);
    for (var i = 0; i < now.seasons.length; i++) {
      var s = now.seasons[i];
      if (next ? s.number === Number(next[1]) && (s.away || []).indexOf(Number(next[2])) >= 0 : !d.play && awayOf(s)) return s;
    }
    return null;
  }

  /* Whether what Play would start is there, and can't be played for now. A film's `now` says so
   * by the press that gets it again or, where there is none, by what its cards are to say. */
  function isAway(d, now) {
    if (d.kind === 'movie') return !!now.again || !!now.plex && now.plex.badge === CANT;
    return !!nextAway(d, now);
  }

  /* ── The button ── */

  function shown(mode, text, icon, more) {
    var b = { mode: mode, text: text, icon: icon || null, pct: null, live: false, seasons: null, href: null, listed: false };
    for (var key in more) b[key] = more[key];
    return b;
  }

  function onItsWay(x, now) {
    var p = pill(x, now);
    if (p.state === 'ready') return shown('play', 'Play', 'i-play', { href: p.play });
    if (now.setup && SEARCHED[x.state]) return shown('way', p.text, 'i-clock');
    var at = stands(x, now);
    if (at) {
      // The bar of the list's row, which also shows how far a download that stands still had got.
      var far = p.pct === null && x.percent > 0 ? x.percent : p.pct;
      return shown('way', at.text, at.icon, { pct: at.icon === 'i-hard-drive' ? null : far, live: at.text === D().word('finding') });
    }
    var why = held(x);
    if (why && !stalled(x.state, now.outage)) return shown('way', heldText(x, why), why === 'room' ? 'i-hard-drive' : why === 'none' ? 'i-magnifying-glass' : 'i-clock', { pct: x.state === 'downloading' ? p.pct : null });
    return shown('way', wayText(x, now, p), ICONS[x.state], { pct: p.pct, live: p.live || isLooking(x) });
  }

  /* What is said of *x*, a title or a season's part, by where it stands (`wait`), as the list's row
   * of it says it: {text, icon}; null where how far it is, or its day, says more. */
  function stands(x, now) {
    var wait = x.wait;
    if (wait === 'hold' || D().stops(wait, now.outage)) return { text: 'On hold', icon: 'i-clock' };
    if (wait === 'room') return { text: D().space(x), icon: 'i-hard-drive' };
    if (!D().word(wait) || (wait === 'placing' && now.outage)) return null;
    var icons = { waiting: 'i-clock', getting: 'i-download', placing: 'i-check' };
    return { text: D().word(wait), icon: icons[wait] || 'i-magnifying-glass' };
  }

  /* One that waits for its turn, or is tried again after a hitch, is on its way like any other. */
  function wayText(x, now, p) {
    var at = stands(x, now);
    if (at) return at.text;
    if (x.state === 'needs_attention') return D().word('getting');
    if (x.state === 'queued' && !stalled(x.state, now.outage)) return D().word('waiting');
    return SEARCHED[x.state] ? looked(x) : p.text;
  }

  /* Whether asking works at all just now. */
  W.takes = function (now) { return !/^(off|starting|engine|unavailable)$/.test(now.outage || ''); };

  /* What the button would ask for: {text, seasons}, {wait} for what is only to be waited
   * for, or null. */
  function toGet(d, now) {
    if (d.kind === 'movie') {
      var film = now.evicted ? 'Get it back' : now.airs ? 'Get it when it’s out' : 'Get this film';
      return d.in_library ? null : { text: film, seasons: null };
    }
    var can = [];
    var out = [];
    var deleted = [];
    var soon = null;
    for (var i = 0; i < now.seasons.length; i++) {
      var s = now.seasons[i];
      if (s.number && s.askable && s.refusal === 'removed') {
        deleted.push(s.number);
      } else if (s.number && s.askable) {
        can.push(s.number);
        if (s.status !== 'not_out') out.push(s.number);
      } else if (s.status === 'not_out' && s.asked && !soon) {
        soon = s;
      }
    }
    // What an admin deleted is brought back by a press that says so, never among others.
    if (!can.length && deleted.length) {
      return { text: deleted.length === 1 ? 'Get ' + nameOf(d, deleted[0]) + ' back' : 'Get it back', seasons: deleted };
    }
    if (!can.length) return soon ? { wait: soon.airs ? 'Out ' + day(soon.airs, true) : 'Not out yet' } : null;
    var one = can.length === 1 ? can[0] : out.length > 5 ? out[0] : null;
    if (one !== null) return { text: 'Get ' + nameOf(d, one), seasons: [one] };
    if (deleted.length) return { text: 'Get ' + plural(can.length, 'season'), seasons: can };
    // A show not followed yet is asked for whole, so that later seasons come too.
    return { text: 'Get the whole show', seasons: now.tracked ? can : null };
  }

  W.stand = function (d, now, admin) {
    var b = standing(d, now, admin);
    b.away = isAway(d, now);
    b.listed = isListed(now, admin);
    return b;
  };

  /* A viewer's Downloads have only what they asked for themselves. */
  function isListed(now, admin) { return admin || !!now.item && !!now.item.mine; }

  function standing(d, now, admin) {
    var away = isAway(d, now);
    if (d.play && d.in_library && !away) return shown('play', d.play.label || 'Play', 'i-play', { href: d.play.href });
    // Its files are here already: asking would fetch them a second time, but where the file is
    // lost. A show's get asks only for the seasons that lack something.
    // Got again, what can't be played for now stands as any download does.
    if ((now.plex || now.again) && d.kind === 'movie' && !(away && now.item)) {
      var again = now.again || now.plex.request;
      return again && W.takes(now) ? shown('get', AGAIN, 'i-download', { again: now.again || null }) : shown('none', '', null);
    }
    var gone = nextAway(d, now);
    if (gone) {
      if (gone.part) return onItsWay(now.item || gone.part, now);
      if (gone.again && W.takes(now)) return shown('get', 'Get ' + nameOf(d, gone.number) + ' again', 'i-download', { again: gone.again });
      return now.item ? onItsWay(now.item, now) : shown('none', '', null);
    }
    if (now.item) {
      if (d.kind === 'movie' && now.airs && AWAITED[now.item.state]) return shown('way', now.comes, 'i-clock', { badge: now.comes_short });
      return onItsWay(now.item, now);
    }
    var lead = leading(now.seasons);
    if (lead) return onItsWay(lead.part, now);
    var get = toGet(d, now);
    var ask = d.download || d.seasons_request;
    var starting = now.outage === 'starting' || (!!d.download && d.download.answered === false);
    // Which seasons a show has is not known before mediaman has started.
    var unread = !get && starting && !now.stalled && d.kind === 'show' && !now.seasons.length;
    if ((!get && !unread) || now.outage === 'off' || !ask) return shown('none', '', null);
    if (get && get.wait) return shown('way', get.wait, 'i-clock');
    if (starting && !now.stalled) return shown('off', 'Checking…', null, { live: true });
    var off = starting || now.outage === 'engine' || now.outage === 'unavailable';
    return shown(off ? 'off' : 'get', get.text, 'i-download', { seasons: get.seasons });
  }

  /* ── The line under it ── */

  function say(text, more) {
    var l = { text: text, link: null };
    for (var key in more) l[key] = more[key];
    return l;
  }

  /* *text* and then what is said of email, either of which may be nothing. */
  function withMail(text, mail) {
    if (!mail) return text ? say(text) : null;
    return say(text && mail.text ? text + ' ' + mail.text : text || mail.text, { link: mail.link });
  }

  /* What is said of email: before asking, what will happen; after, only what will. */
  function mailOf(now, asked, mine) {
    if (asked && !mine) return null;
    if (now.mail === 'on') return !asked || now.mailed ? say(MAILED) : null;
    if (now.mail === 'off') return say('Ready emails are off for you.', { link: { act: 'mail', text: 'Turn them on' } });
    if (now.mail === 'none') return say('', { link: { act: 'mail', text: 'Add your email to hear when it’s ready.' } });
    return null;
  }

  W.told = function () { return keepLooking({}, false); };

  W.lost = function (n) { return 'The files of ' + n + ' episodes can’t be found, so they can’t be played just now.'; };

  W.missing = function (n) { return n === 1 ? 'Get the missing film' : 'Get the missing ' + n; };

  /* What is spare is what may be used beside what is always kept free. */
  W.room = function (size) {
    if (!size) return '';
    var spare = known(size.spare) && size.spare > 0 ? D().gb(size.spare) + ' is spare' : '';
    if (!known(size.low) || !known(size.high)) return spare ? spare + '.' : '';
    var usual = 'Usually ' + (size.low < size.high ? D().gb(size.low).replace(' GB', '') + ' to ' : '') + D().gb(size.high);
    if (!known(size.spare)) return usual + '.';
    if (size.high <= size.spare) return usual + '. ' + spare + '.';
    return usual + (spare ? ', and ' + spare : '') + '. ' + (!size.evicts ? 'It may have to wait for room.'
      : 'Older titles ' + (size.low > size.spare ? 'will' : 'may') + ' be removed to make room.');
  };

  /* What is said of a copy named *name* that is to take the place of what is here, which plays;
   * '' where there is nothing to say. */
  function copySaid(name, copy, now) {
    var why = held(copy);
    if (why === 'room') return name + ' waits for space';
    if (why === 'none') return copy.copy === 'better' ? '' : 'There’s no other copy yet';
    if (why) return name + ' is on hold';
    if (SEARCHED[copy.state]) return copy.copy === 'better' ? '' : 'Looking for ' + name.charAt(0).toLowerCase() + name.slice(1);
    var it = asItem(copy, now);
    it.play = null;
    it.episodes = [];
    return name + ': ' + wayText(copy, now, D().pill(it, now.outage, { percent: true })).replace(D().word('waiting'), 'on its way').replace(D().word('getting'), 'on its way');
  }

  function copyLine(d, copy, now) {
    var name = copy.copy === 'better' ? 'A better copy' : 'Another copy';
    if (d.kind !== 'movie' && known(copy.season)) {
      name += ' of ' + (copy.some ? copy.some + ' episodes of ' : '') + nameOf(d, copy.season) + (known(copy.episode) ? ', episode ' + copy.episode : '');
    }
    var said = copySaid(name, copy, now);
    return said ? say(said + '.') : null;
  }

  function placeKept(seconds) { return 'Your place is kept, ' + Math.max(1, Math.round(seconds / 60)) + '\u00a0min\u00a0in.'; }

  function filmLine(d, now, admin, playing, size) {
    var item = now.item;
    if (playing) {
      if (now.copy) return copyLine(d, now.copy, now);
      // Back from an eviction, before the library gives their place to the play button.
      return d.kept_place ? say(placeKept(d.kept_place)) : null;
    }
    if (!item) {
      var gone = now.evicted;
      if (gone) return say(gone.said + (gone.kept_place ? ' ' + placeKept(gone.kept_place) : ''));
      // Held by the library, with no Play to show: there is nothing to ask for.
      if (d.in_library) return null;
      if (now.airs) return withMail(now.comes + '.', mailOf(now, false));
      var room = admin && size ? W.room(size) : '';
      if (room) return say(room);
      return withMail('', mailOf(now, false));
    }
    var mail = mailOf(now, true, item.mine);
    if (item.state === 'coming' || (now.airs && AWAITED[item.state])) return withMail('It’s looked for by itself once it’s out.', mail);
    var why = held(item);
    if (why) return why === 'none' ? say(notYet(now, item.mine)) : HELD_UP[why] ? say(heldUp(why, admin)) : null;
    if (item.state === 'downloading') {
      var got = item.size || {};
      return withMail(known(got.done) && known(got.total) ? D().gb(got.done).replace(' GB', '') + ' of ' + D().gb(got.total) + '.' : '', mail);
    }
    return withMail(looksAgain(item), mail);
  }

  /* What is out of order, after what it holds up. */
  function outageNote(now, admin) {
    if (!now.outage) return '';
    var note = D().outage(now.outage, admin);
    return ' ' + (note.line || stopped(note.title));
  }

  /* "Season 3 is", "Specials are". */
  function thatIs(d, number) { return nameOf(d, number) + (number === 0 ? ' are' : ' is'); }

  function showLine(d, now, admin, playing) {
    var seasons = now.seasons;
    if (!seasons.length) return playing ? null : say('No seasons are listed yet. You can ask for it once they are.');
    var have = false;
    var can = [];
    var fresh = null;
    var removed = null;
    var soon = null;
    for (var i = 0; i < seasons.length; i++) {
      var s = seasons[i];
      if (s.status === 'held' || s.status === 'partly_held') have = true;
      if (s.number && s.askable) {
        // An admin alone may bring back what one deleted.
        if (s.refusal === 'removed') {
          removed = removed || s;
        } else {
          can.push(s);
          if (s.status === 'not_asked' && !s.evicted) fresh = fresh || s;
        }
      }
      if (s.status === 'not_out' && !soon) soon = s;
    }
    var job = leading(seasons);
    if (job && job.part.state !== 'coming') {
      var name = nameOf(d, job.number);
      var is = thatIs(d, job.number);
      if (isWhole(job)) {
        return copyLine(d, asCopy(job), now);
      }
      var why = held(job.part);
      var also = seasons.filter(function (s) { return s !== job && !!s.part && SEARCHED[s.part.state] && !isWhole(s); }).length;
      var named = also && SEARCHED[job.part.state] ? name + ' and ' + also + ' more' : '';
      if (why && !stalled(job.part.state, now.outage)) {
        var said = why === 'none' ? keepLooking(now, !now.item || now.item.mine) : heldUp(why, admin) || '';
        if (!have && why === 'none') said = notYet(now, !now.item || now.item.mine);
        if (!have) return said ? say(said) : null;
        return say(why === 'none' && named ? named + ' aren’t here yet. ' + said : name + (why === 'none' ? (job.number ? ' isn’t' : ' aren’t') + ' here yet. ' : (job.number ? ' is ' : ' are ') + (why === 'room' ? 'waiting for space. ' : 'on hold. ')) + said);
      }
      if (!have) {
        var more = seasons.some(function (s) { return s !== job && !!s.part; });
        return withMail(looksAgain(job.part) || (job.number && more ? name + ' comes first.' : ''), mailOf(now, true, !now.item || now.item.mine));
      }
      if (SEARCHED[job.part.state]) return say((named ? named + ' are' : is) + ' being looked for.' + (outageNote(now, admin) || (looksAgain(job.part) && ' ' + looksAgain(job.part))));
      if (stalled(job.part.state, now.outage)) return say(is + ' on hold.' + outageNote(now, admin));
      if (job.part.told === 'in_line') return say(is + ' waiting ' + (job.number === 0 ? 'their' : 'its') + ' turn.');
      var one = lone(job);
      var far = job.part.state !== 'downloading' ? ''
        : known(job.part.several) && !known(job.part.left) ? ': ' + Math.floor(job.part.percent) + '%' +
          (known(job.part.minutes) ? ', the next episode in ' + D().time(job.part.minutes) : '')
        : ': ' + (one ? 'episode ' + one.n + ', ' : '') + pill(job.part, now).text.replace(' · ', ', ');
      return say(is + (job.number === 0 ? ' on their way' : ' on its way') + far + '.');
    }
    if (now.copy) return copyLine(d, now.copy, now);
    // In place, and only for Plex to list.
    if (!playing && now.item && now.item.arriving) return withMail('', mailOf(now, true, now.item.mine));
    function get(text, s) { return W.takes(now) ? { act: 'get', text: text, seasons: [s.number] } : null; }
    if (have && fresh) {
      return say(nameOf(d, fresh.number) + ' is out, but not here yet.', { link: get('Get it', fresh) });
    }
    if (have && removed && admin) {
      return say(nameOf(d, removed.number) + ' was deleted.', { link: get('Get it back', removed) });
    }
    if (!have && can.length > 1) {
      var out = can.filter(function (s) { return s.status !== 'not_out'; }).length;
      var later = soon && soon.airs ? ', and ' + nameOf(d, soon.number) + ' when it comes out on ' + day(soon.airs) : '';
      if (out > 5) return say('It’s a long one, so it starts at the beginning. Get more below.');
      if (out) return say(plural(out, 'season') + ' now' + later + '. Or pick below.');
    }
    if (!have && seasons.every(function (one) { return !one.number || one.refusal === 'removed'; })) {
      return say(admin ? 'Deleted.' : 'An admin deleted this show, and only an admin can bring it back.');
    }
    if (!soon) return now.follows ? say('New seasons come by themselves.') : null;
    var when = soon.airs ? ' comes out on ' + day(soon.airs) + '.' : ' isn’t out yet.';
    return say(nameOf(d, soon.number) + when + (soon.asked ? ' It’s looked for by itself once it’s out.' : ''));
  }

  /* *line* of a title that others asked for: this person is told of it only where they ask to be. */
  function askedByOthers(d, now, line) {
    var text = (line && line.text ? line.text + ' ' : '') + 'It was asked for already.';
    if (line && line.link) return say(text, { link: line.link });
    if (now.mail === 'on' && (d.download || d.seasons_request)) {
      var coming = now.seasons.filter(function (s) { return s.part; }).map(function (s) { return s.number; });
      // In place and only to be listed, it is the season of what arrived.
      if (!coming.length && known(now.item.season)) coming = [now.item.season];
      if (d.kind !== 'movie' && !coming.length) return line ? say(text) : null;
      return say(text, { link: { act: 'get', text: 'Email me when it’s ready', seasons: d.kind === 'movie' ? null : coming } });
    }
    return withMail(text, mailOf(now, false));
  }

  W.line = function (d, now, admin, size) {
    if (now.lost) {
      var away = window.MM.reach.words(now.readAt);
      return say(away.title + '. ' + away.line);
    }
    var playing = W.stand(d, now, admin).mode === 'play';
    var outage = now.outage;
    if (!playing) {
      if (d.in_library && PLEX_SAYS[d.plex_error]) return say(PLEX_SAYS[d.plex_error]);
    }
    if (now.plex && !(now.item && isAway(d, now))) return say(now.plex.note);
    var gone = nextAway(d, now);
    if (gone && !gone.part && !now.item) {
      return say(CANT_LINE + (W.stand(d, now, admin).mode === 'get' ? ', or you can get it again.' : '.'));
    }
    if (!playing) {
      if (now.setup) return say(now.setup);
      if (outage === 'off') {
        return admin ? say('Not here, and downloading is switched off.', { link: { act: 'settings', text: 'Turn it on' } })
          : say('This isn’t in the library yet.');
      }
      if (outage === 'starting') {
        return now.stalled ? say('mediaman is starting up. Try again in a minute.', { link: { act: 'refresh', text: 'Try again' } }) : null;
      }
      // With the download program out or paused, asking still works: said only of what waits.
      if (outage && (outage === 'engine' || outage === 'unavailable' || now.item || leading(now.seasons))) {
        var note = D().outage(outage, admin);
        return say(stopped(note.title) + (note.line ? ' ' + note.line : ''));
      }
    }
    var line = null;
    if (d.kind === 'movie') line = filmLine(d, now, admin, playing, size);
    else {
      // Being got again, it says only what a film then does: that an email is to come.
      if (gone && gone.part && !held(gone.part)) line = withMail('', mailOf(now, true, !now.item || now.item.mine));
      line = line || showLine(d, now, admin, playing);
    }
    return playing || !now.item || isListed(now, admin) ? line : askedByOthers(d, now, line);
  };

  /* ── A season's row ── */

  function row(mark, text, more) {
    var r = { mark: mark, pct: null, text: text, press: null };
    for (var key in more) r[key] = more[key];
    return r;
  }

  function stalled(state, outage) { return !!outage && outage !== 'unreached' && outage !== 'signedout' && HELD[state] === true; }

  /* The one episode that downloads of a longer season, or null: how far it is, is not how far
     the season is. Where more of it has come lately, its part says how far all of that is. */
  function lone(s) {
    var coming = s.coming || [];
    if (s.part && known(s.part.several)) return null;
    return coming.length === 1 && (s.all || s.out) !== 1 ? coming[0] : null;
  }

  /* How much of the *count* episodes of a season is here or has come, for its bar: of episodes that
     come each by itself what one has is only its share, or the bar would fall back as one lands. */
  function come(s, count) {
    var coming = s.coming || [];
    var have = s.have || 0;
    if (!count || (!have && !coming.length)) return s.part ? s.part.percent : null;
    var part = coming.reduce(function (sum, e) { return sum + (e.percent || 0); }, 0);
    return (have * 100 + part) / Math.max(count, have + coming.length);
  }

  /* A season nothing of which is here, and that something brings. */
  function broughtRow(s, now) {
    var p = s.part;
    var one = lone(s);
    var which = one ? 'Episode ' + one.n + ' · ' : '';
    var halted = stalled(p.state, now.outage);
    if (now.setup && SEARCHED[p.state]) return row('wait', 'Not looking yet');
    var at = stands(p, now);
    // One almost ready keeps its ring, below.
    if (at && !(p.state === 'almost_ready' && p.wait === 'placing')) {
      var mode = { room: 'room', finding: 'look', looking: held(p) === 'none' ? 'lost' : 'look' }[p.wait] || 'wait';
      return row(mode, p.wait === 'room' ? at.text + '. It carries on by itself' : at.text);
    }
    var why = halted ? '' : held(p);
    if (why === 'room') return row('room', D().space(p) + '. It carries on by itself');
    if (why) return row(why === 'none' ? 'lost' : 'wait', heldText(p, why));
    switch (p.state) {
      case 'downloading':
        return row('dl', which + pill(p, now).text, { pct: come(s, s.all || s.out) });
      case 'almost_ready':
        return row('dl', which + (halted ? 'On hold' : D().word('placing')), { pct: which || known(p.several) ? come(s, s.all || s.out) : 100 });
      case 'queued':
        return row('wait', halted ? 'On hold' : D().word('waiting'));
      case 'needs_attention':
        return row('wait', D().word('getting'));
      case 'waiting_for_space':
        return row('wait', 'On hold');
      case 'coming':
        return row('wait', p.day ? 'Out ' + day(p.day, true) : 'Not out yet');
      default:
        return row('look', looked(p));
    }
  }

  /* The episodes of a partly held season that are looked for, as a sentence's subject and verb:
   * all that are missing, or where the others are not wanted, how many. */
  function theRest(s) {
    var n = s.stopped ? s.out - s.have - s.stopped : 0;
    return n > 1 ? n + ' more are' : n === 1 ? 'One more is' : 'The rest is';
  }

  /* What is said of the episodes of a partly held season that are not here. */
  function restOf(s, now) {
    var p = s.part;
    var next = s.airs ? 'The next one airs on ' + day(s.airs) : '';
    if (p) {
      if (stalled(p.state, now.outage)) return theRest(s) + ' on hold';
      var why = held(p);
      if (why) return why === 'room' && p.making ? 'Making room for the rest' : theRest(s) + (why === 'room' ? ' waiting for space' : why === 'none' ? ' not found yet' : ' on hold');
      var coming = s.coming || [];
      if (coming.length > 1) return coming.length + ' episodes are coming';
      if (coming.length) return 'Episode ' + coming[0].n + ' is coming' + (known(coming[0].percent) ? ', ' + Math.floor(coming[0].percent) + '%' : '');
      if (p.state === 'downloading') return theRest(s) + ' coming' + (known(p.percent) ? ', ' + Math.floor(p.percent) + '%' : '');
      if (p.state === 'almost_ready') return theRest(s) + ' nearly there';
      if (p.told === 'in_line') return theRest(s) + ' waiting ' + (/^The|^One/.test(theRest(s)) ? 'its' : 'their') + ' turn';
      if (p.state === 'queued' || p.state === 'needs_attention') return theRest(s) + ' coming';
      if (p.state === 'coming') return next;
      return now.setup ? '' : theRest(s) + ' looked for';
    }
    if (next && s.have >= s.out) return next;
    if (s.stopped && (!s.asked || s.out - s.have <= s.stopped)) return next;
    // With no list of downloads what brings it cannot be told, only that it does not move.
    return !s.asked ? next : W.takes(now) ? theRest(s) + ' looked for' : theRest(s) + ' on hold';
  }

  /* An admin may cancel what of a season is on its way, till it is being put in its place. */
  W.season = function (s, admin, now, listed) {
    now = now || {};
    var r = seasonRow(s, admin, now, listed || {});
    var copy = s.status === 'held' && r.mark !== 'away' ? W.copyOf(s, now) : '';
    if (copy) r.text += (r.text ? ' · ' : '') + copy;
    if (admin && !r.press && s.asked && s.part && s.part.state !== 'almost_ready' && !isWhole(s) && W.takes(now)) r.press = { act: 'cancel', text: 'Cancel' };
    brief(r, s, admin, now);
    return r;
  };

  /* *r*'s words cut for a season's row, its header and the sentence over its episodes. */
  function brief(r, s, admin, now) {
    r.short = r.text;
    r.rest = '';
    r.over = r.text && stopped(r.text);
    // Said once, beside its press: nothing stands over its episodes.
    if (r.mark === 'away') r.over = '';
    else if (s.status === 'partly_held') {
      var cut = r.text.indexOf(' · ');
      if (cut >= 0) {
        r.short = r.text.slice(0, cut);
        r.rest = r.text.slice(cut + 3);
      }
      var count = s.all || s.out;
      var missing = count && known(s.have) ? count - s.have : 0;
      var said = missing > 0 ? missing + ' of ' + plural(count, 'episode') + (missing === 1 ? ' isn’t here.' : ' aren’t here.') : 'Some of this season isn’t here.';
      r.over = !s.part && r.press && r.press.act === 'get' || !r.rest ? said : stopped(r.rest);
    } else if (isWhole(s)) {
      r.short = r.over = '';
      r.rest = W.copyOf(s, { copy: asCopy(s), outage: now.outage });
    } else if (s.part) {
      if (r.mark === 'room') {
        r.short = 'On hold';
        r.rest = r.text;
      } else if (r.mark === 'dl') r.over = r.text;
    } else if (s.refusal === 'leaving') {
      r.short = 'Leaving soon';
      r.rest = 'About to be evicted';
      r.over = stopped(r.rest);
    } else if (s.refusal || s.evicted && s.status !== 'held') {
      r.short = 'Not here';
      r.rest = s.refusal === 'removed' ? deletedSaid(admin) : s.refusal === 'not_listed' ? 'Can’t be asked for yet' : s.evicted.said.replace(/\.$/, '');
      r.over = stopped(r.rest);
    } else if (s.status === 'held') {
      r.short = r.over = '';
      r.rest = W.copyOf(s, now);
    } else if (s.status === 'not_out') {
      r.over = (s.airs ? 'Out on ' + day(s.airs) + '.' : 'Not out yet.') + (s.asked ? ' It’s looked for by itself once it’s out.' : '');
    } else if (s.status === 'waiting_for_space') {
      r.short = 'On hold';
      r.rest = r.text;
    } else if (r.mark === 'off') {
      r.short = 'Not here';
      r.over = 'None of this season is here yet.';
    }
  }

  /* Said apart of the episodes the guide lists no longer: the season is whole without them. */
  W.unlisted = function (s, now) {
    if (!s || !now || !s.unlisted || s.refusal || s.evicted) return '';
    var one = s.unlisted === 1;
    var sought = now.setup || !W.takes(now) ? 0 : s.sought;
    return s.unlisted + ' more ' + (one ? 'is' : 'are') + ' no longer in the episode guide.' +
      (sought ? ' mediaman still looks for ' + (one ? 'it' : sought < s.unlisted ? sought + ' of them' : 'them') + '.' : '');
  };

  /* What is said of a copy that is to take the place of the season's; '' where none is. */
  W.copyOf = function (s, now) {
    var copy = now.copy;
    if (!copy || copy.season !== s.number) return '';
    return copySaid((copy.copy === 'better' ? 'A better copy' : 'Another copy') + (known(copy.episode) ? ' of episode ' + copy.episode : copy.some ? ' of ' + copy.some + ' episodes' : ''), copy, now);
  };

  /* Who did it tells a viewer why it is gone. */
  function deletedSaid(admin) { return admin ? 'Deleted' : 'Deleted by an admin'; }

  function seasonRow(s, admin, now, listed) {
    var count = s.all || s.out || listed.episode_count;
    var episodes = count ? plural(count, 'episode') : '';
    var lead = episodes ? episodes + ' · ' : '';
    // Of a season only some of which is wanted, an admin may get the rest.
    var more = s.askable || (admin && s.stopped > 0 && s.asked);
    function get(text) { return more && W.takes(now) ? { act: 'get', text: text } : null; }

    // Being got again, it stands as any download does.
    if (awayOf(s) && !s.part) {
      var cant = W.gone(s) ? CANT : plural(awayOf(s), 'episode') + ' can’t be played right now';
      return row('away', cant, { press: s.again && W.takes(now) ? { act: 'anew', text: AGAIN } : null });
    }

    if (s.status === 'partly_held') {
      if (!known(s.have)) return row('part', 'Partly here', { press: get('Get') });
      var here = s.have + ' of ' + count + ' here';
      var far = { pct: count ? Math.min(100, come(s, count)) : null };
      var rest = restOf(s, now);
      far.press = get('Get');
      return row('part', rest ? here + ' · ' + rest : here, far);
    }
    // All of it is here, and only a file of it is to be replaced.
    if (isWhole(s)) {
      return row('here', lead + W.copyOf(s, { copy: asCopy(s), outage: now.outage }));
    }
    if (s.part) return broughtRow(s, now);
    if (s.refusal === 'removed') return row('off', deletedSaid(admin), { press: admin ? get('Get back') : null });
    if (s.refusal === 'leaving') return row('here', lead + 'About to be evicted', { press: admin ? { act: 'keep', text: 'Keep' } : null });
    if (s.refusal === 'not_listed') return row('off', lead + 'Can’t be asked for yet');
    if (s.status === 'held') return row('here', s.airs && s.out ? 'All ' + s.out + ' out so far are here' : episodes || 'Here');
    if (s.evicted) return row('off', s.evicted.said.replace(/\.$/, ''), { press: get('Get back') });
    if (s.status === 'not_out') {
      var when = s.airs ? 'Out ' + day(s.airs, true) : 'Not out yet';
      return s.asked ? row('wait', when) : row('off', when, { press: get('Get it then') });
    }
    if (s.status === 'queued' || s.status === 'needs_attention') return row('wait', D().word(s.status === 'queued' ? 'waiting' : 'getting'));
    if (s.status === 'downloading') return row('dl', 'Downloading');
    if (s.status === 'waiting_for_space') return row('room', D().space(s) + '. It carries on by itself');
    if (s.status === 'asked') return row('wait', 'Asked for');
    var year = listed.year || (listed.air_date || '').slice(0, 4);
    return row('off', [episodes, year].filter(Boolean).join(' · '), { press: get('Get') });
  }

  /* What every season of a fold has in common: the caller folds only those alike. */
  function ofRun(list, now, admin) {
    var s = list[0];
    if (awayOf(s) && !s.part) return CANT;
    if (s.part) {
      if (s.part.state === 'coming') return 'Not out yet';
      if (now.setup && SEARCHED[s.part.state]) return 'Not looking yet';
      var at = stands(s.part, now);
      // Said of several seasons at once.
      if (at) return at.text === D().word('waiting') ? 'Waiting their turn' : at.text;
      var why = held(s.part);
      return why ? heldText(s.part, why) : SEARCHED[s.part.state] ? looked(s.part) : s.part.state === 'queued' ? 'Waiting their turn' : 'On their way';
    }
    if (s.refusal === 'removed') return deletedSaid(admin);
    if (s.refusal === 'leaving') return 'About to be evicted';
    if (s.refusal === 'not_listed') return 'Can’t be asked for yet';
    if (s.status === 'held') return 'All here';
    if (s.status === 'partly_held') return 'Partly here';
    if (s.status === 'not_out') return 'Not out yet';
    if (!s.evicted) return 'Not here';
    // "Evicted yesterday", without what for; its day too only where they all share it.
    var when = list.map(function (one) { return one.evicted ? one.evicted.said.split(/ to | because |\./)[0] : ''; });
    return when.every(function (w) { return w === when[0]; }) ? when[0] : 'Evicted';
  }

  W.run = function (list, now, admin) {
    now = now || {};
    return { mark: W.season(list[0], false, now).mark, text: ofRun(list, now, admin) };
  };

  W.episode = function (m, s, now) {
    now = now || {};
    if (m.why) return m.why;
    var p = s.part;
    var coming = s.coming || [];
    for (var i = 0; i < coming.length; i++) {
      if (coming[i].n === m.number && known(coming[i].percent)) {
        return Math.floor(coming[i].percent) + '% · ' + (stalled('downloading', now.outage) ? 'on hold' : 'on its way');
      }
    }
    // Of a season nobody asked for and none of which is here, the day it was on says more.
    if (m.state === 'stopped') return s.asked ? 'Not fetched' : s.have ? 'Not asked for' : m.day ? day(m.day, true) : 'Not fetched';
    if (m.state === 'landed') return D().word('placing');
    if (m.state === 'later') return m.day ? 'Out ' + day(m.day, true) : 'Not out yet';
    if (m.state === 'moving') {
      if (stalled('downloading', now.outage)) return 'On hold';
      return p && p.state === 'downloading' && !coming.length ? 'Coming with the season' : 'On its way';
    }
    if (now.setup) return 'Not looking yet';
    if (!W.takes(now)) return 'On hold';
    return p && SEARCHED[p.state] && held(p) ? NOT_YET : 'Looking for it';
  };
})();
