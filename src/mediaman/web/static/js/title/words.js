/* How a title and each of its seasons stand, in words, for its page, a card's preview and the
 * TV. *d* is the title's answer, *now* its `now`. What is on its way is said by
 * js/downloads/say.js. On MM.title.words:
 *
 *   stand(d, now, admin)     the one button: {mode, text, icon, pct, live, seasons, href}
 *                              mode     play, get, way, stuck, off (not to be pressed yet), none
 *                              icon     a symbol of _icons.html, or null
 *                              seasons  what a get asks for: their numbers, null for all of it
 *                              href     where play goes
 *                              listed   whether this person's Downloads have it, on way and stuck
 *   line(d, now, admin, size)
 *                            the line under it: {text, bad, link} or null. link is
 *                            {act, text, seasons}, act: get, downloads, settings, mail, refresh
 *   season(s, admin, now, listed)
 *                            one of now.seasons: {mark, pct, text, bad, press}; *listed* is what
 *                            the title's own answer holds of it: {episode_count, year, air_date}
 *                              mark     here, part, dl, wait, room, look, lost, bad, off
 *                              press    {act, text} or null, act: get, keep, downloads
 *   run(list, now)           alike seasons folded into one row: {mark, text}
 *   episode(m, s, now)       what is said of an episode of season *s* that is not here
 *   told(x, admin, outage)   why now.item or a season's part has nothing yet, and when it looks
 *   room(size)               what it takes and what is free, of an admin's {low, high, free}
 *   missing(n)               the press for the n films of a collection that are not here
 *   lost(n)                  what is said over a season of its n episodes whose files are lost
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
  var ICONS = { almost_ready: 'i-check', queued: 'i-clock', paused: 'i-clock', coming: 'i-clock', waiting_for_space: 'i-hard-drive',
    needs_attention: 'i-circle-exclamation', searching: 'i-magnifying-glass', stuck: 'i-magnifying-glass', given_up: 'i-magnifying-glass' };
  var SEARCHED = { searching: true, stuck: true, given_up: true };
  var HELD = { downloading: true, almost_ready: true, queued: true, waiting_for_space: true };
  // A film not out yet that stands like this only waits for its day, whatever a search says.
  var AWAITED = { searching: true, stuck: true, given_up: true, coming: true, queued: true };
  // Which of several seasons on their way speaks for the show.
  var ORDER = ['almost_ready', 'downloading', 'waiting_for_space', 'paused', 'queued', 'searching', 'stuck', 'given_up', 'coming', 'needs_attention'];
  var NONE_FIT = {
    rules: ['It doesn’t fit its quality rules.', 'None fits its quality rules.'],
    refused: ['It failed before.', 'All of them failed before.'],
    room: ['There’s no room for it.', 'There’s no room for any of them.']
  };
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
  function stopped(text) { return /[.!?]$/.test(text) ? text : text + '.'; }

  /* "14 March", or "14 Mar" where *short*; with its year when that is another one. */
  function day(iso, short) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
    if (!m) return '';
    var month = MONTHS[Number(m[2]) - 1];
    var year = Number(m[1]) === new Date(Date.now()).getFullYear() ? '' : ' ' + m[1];
    return Number(m[3]) + (short ? '\u00a0' + month.slice(0, 3) : ' ' + month) + year;
  }

  function ago(iso) {
    var minutes = Math.floor((Date.now() - new Date(iso).getTime()) / 60000);
    if (!(minutes >= 1)) return 'just now';
    if (minutes < 60) return minutes + ' min ago';
    if (minutes < 1440) return Math.floor(minutes / 60) + ' h ago';
    return plural(Math.floor(minutes / 1440), 'day') + ' ago';
  }

  function nameOf(d, number) {
    var all = (d.seasons || []).concat(d.more_seasons || []);
    for (var i = 0; i < all.length; i++) {
      if (all[i].number === number && all[i].name) return all[i].name;
    }
    return number === 0 ? 'Specials' : 'Season ' + number;
  }

  /* *x*, now.item or a season's part, as say.js takes it. A part has no group: it is on its
   * way until its first search has ended. Where it is stuck, only an admin's is to be mended. */
  function asItem(x, now, admin) {
    var it = {};
    for (var key in x) it[key] = x[key];
    if (isStuck(it)) it.group = admin ? 'needs' : 'way';
    // A search that only waits is past "way": there, one with nothing told reads as looking.
    else if (!it.group) it.group = it.told || (SEARCHED[it.state] && !it.looking) ? 'looking' : 'way';
    if (known(it.several)) it.coming = it.several; // a season's `coming` lists its episodes
    it.setup = now.setup;
    it.can = admin ? ['look'] : [];
    return it;
  }

  function isStuck(x) { return x.state === 'needs_attention' || (x.state === 'paused' && !!x.stuck); }

  /* Whether *x* only waits for room: it goes on by itself, and no title is going for it now. */
  function waitsForRoom(x) { return x.state === 'waiting_for_space' ? !x.making : isStuck(x) && x.stuck === 'room'; }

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

  function pill(x, now, admin) { return D().pill(asItem(x, now, admin), now.outage, { percent: true }); }

  /* What holds up a stuck *x*, as an admin is told it. */
  function whyStuck(x) {
    var it = asItem(x, {}, true);
    it.group = 'needs';
    return stopped(D().why(it));
  }

  /* The same of a season's part, beside the season's name. */
  function whyPart(x) { return whyStuck(x).replace(/^Season \d+, episode /, 'Episode '); }

  /* The same as a viewer is told it: whether it goes on by itself, or waits for an admin. */
  function stuckTold(x, admin) { return admin ? whyStuck(x) : D().say(asItem(x, {}, false)).sub; }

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

  /* ── The button ── */

  function shown(mode, text, icon, more) {
    var b = { mode: mode, text: text, icon: icon || null, pct: null, live: false, seasons: null, href: null, listed: false };
    for (var key in more) b[key] = more[key];
    return b;
  }

  function onItsWay(x, now, admin) {
    var p = pill(x, now, admin);
    if (p.state === 'ready') return shown('play', 'Play', 'i-play', { href: p.play });
    var icon = now.setup && SEARCHED[x.state] ? 'i-clock' : ICONS[x.state];
    return shown(isStuck(x) ? 'stuck' : 'way', p.text, icon, { pct: p.pct, live: p.live });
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
    b.listed = isListed(now, admin);
    return b;
  };

  /* A viewer's Downloads have only what they asked for themselves. */
  function isListed(now, admin) { return admin || !!now.item && !!now.item.mine; }

  function standing(d, now, admin) {
    if (d.play && d.in_library) return shown('play', d.play.label || 'Play', 'i-play', { href: d.play.href });
    // Its files are here already: asking would fetch them a second time, but where the file is
    // lost. A show's get asks only for the seasons that lack something.
    if (now.plex && d.kind === 'movie') {
      return now.plex.request && W.takes(now) ? shown('get', AGAIN, 'i-download') : shown('none', '', null);
    }
    if (now.item) {
      if (d.kind === 'movie' && now.airs && AWAITED[now.item.state]) return shown('way', 'Out ' + day(now.airs, true), 'i-clock');
      return onItsWay(now.item, now, admin);
    }
    var lead = leading(now.seasons);
    if (lead) return onItsWay(lead.part, now, admin);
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
    var l = { text: text, bad: false, link: null };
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

  W.told = function (x, admin, outage) {
    var it = asItem(x, {}, admin);
    var seen = admin && x.seen;
    var text;
    var next = '';
    delete it.next_look;
    var bare = D().facts(it, outage);
    if (x.next_look && x.told !== 'unavailable' && x.told !== 'daily_limit' && outage !== 'client' && outage !== 'paused' && outage !== 'waiting') {
      it.next_look = x.next_look;
      next = D().facts(it, outage).slice(bare.length).trim();
    }
    if (seen && seen.n && !x.asks && (x.told === 'none_found' || x.told === 'none_taken' || x.told === 'no_space')) {
      var why = NONE_FIT[seen.why];
      var copies = plural(seen.n, 'copy', 'copies') + ' seen';
      text = why ? copies + '. ' + why[seen.n === 1 ? 0 : 1] : copies + ', none good enough.';
    } else {
      text = bare;
    }
    var looked = admin && x.last_look ? 'Looked ' + ago(x.last_look) + '.' : '';
    return [looked, text, next].filter(Boolean).join(' ');
  };

  W.lost = function (n) { return 'The files of ' + n + ' episodes can’t be found, so they can’t be played just now.'; };

  W.missing = function (n) { return n === 1 ? 'Get the missing film' : 'Get the missing ' + n; };

  W.room = function (size) {
    if (!size) return '';
    var free = known(size.free) ? D().gb(size.free) + ' is free' : '';
    if (!known(size.low) || !known(size.high)) return free ? free + '.' : '';
    var usual = 'Usually ' + (size.low < size.high ? D().gb(size.low).replace(' GB', '') + ' to ' : '') + D().gb(size.high);
    if (!free) return usual + '.';
    if (size.high > size.free) return usual + ', and ' + free + '. It may have to wait for room.';
    return usual + '. ' + free + '.';
  };

  /* How the copy itself stands: what is here plays, which is no news of the copy. */
  function ownPill(copy, now, admin) {
    var it = asItem(copy, now, admin);
    it.play = null;
    it.episodes = [];
    return D().pill(it, now.outage, { percent: true }).text;
  }

  function copyLine(d, copy, now, admin) {
    var name = copy.copy === 'better' ? 'A better copy' : 'Another copy';
    if (d.kind !== 'movie' && known(copy.season)) {
      name += ' of ' + (copy.some ? copy.some + ' episodes of ' : '') + nameOf(d, copy.season) + (known(copy.episode) ? ', episode ' + copy.episode : '');
    }
    // One that only waits for room goes on by itself, and is no trouble.
    if (waitsForRoom(copy)) {
      return say(name + ' waits for space. ' + (isStuck(copy) ? stuckTold(copy, admin) : D().waitsWhy(asItem(copy, now, admin))));
    }
    // What is asked says all there is: beside it a copy may only wait for room.
    if (copy.stuck === 'doubt') return say(stuckTold(copy, admin), { bad: admin });
    if (isStuck(copy)) return say(name + ' is stuck. ' + stuckTold(copy, admin), { bad: admin });
    if (SEARCHED[copy.state]) {
      return say(isLooking(copy) ? 'Looking for ' + name.charAt(0).toLowerCase() + name.slice(1) + '.'
        : name + ' is looked for when its turn comes.');
    }
    return say(name + ': ' + ownPill(copy, now, admin) + '.');
  }

  function placeKept(seconds) { return 'Your place is kept, ' + Math.max(1, Math.round(seconds / 60)) + '\u00a0min\u00a0in.'; }

  function filmLine(d, now, admin, playing, size) {
    var item = now.item;
    if (playing) {
      if (now.copy) return copyLine(d, now.copy, now, admin);
      // Back from an eviction, before the library gives their place to the play button.
      return d.kept_place ? say(placeKept(d.kept_place)) : null;
    }
    if (!item) {
      var gone = now.evicted;
      if (gone) return say(gone.said + (gone.kept_place ? ' ' + placeKept(gone.kept_place) : ''));
      // Held by the library, with no Play to show: there is nothing to ask for.
      if (d.in_library) return null;
      if (now.airs) return withMail('Out ' + day(now.airs) + '.', mailOf(now, false));
      var room = admin && size ? W.room(size) : '';
      if (room) return say(room);
      return withMail('', mailOf(now, false));
    }
    if (isStuck(item)) {
      return admin ? say(whyStuck(item), { bad: true, link: { act: 'downloads', text: 'See it in Downloads' } })
        : say(stuckTold(item, false));
    }
    var mail = mailOf(now, true, item.mine);
    if (item.state === 'coming' || (now.airs && AWAITED[item.state])) return withMail('It’s looked for by itself once it’s out.', mail);
    if (item.state === 'waiting_for_space') return say('It carries on by itself as soon as there is room.');
    if (item.state === 'downloading' && item.told) return say(D().toldAs(item.told, admin));
    if (item.state === 'downloading') {
      var got = item.size || {};
      return withMail(known(got.done) && known(got.total) ? D().gb(got.done).replace(' GB', '') + ' of ' + D().gb(got.total) + '.' : '', mail);
    }
    if (SEARCHED[item.state] && !isLooking(item)) return say(W.told(item, admin, now.outage));
    return withMail('', mail);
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
    var stuck = null;
    var have = false;
    var can = [];
    var fresh = null;
    var removed = null;
    var soon = null;
    for (var i = 0; i < seasons.length; i++) {
      var s = seasons[i];
      if (s.part && isStuck(s.part) && !stuck) stuck = s;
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
    if (stuck) {
      var held = thatIs(d, stuck.number) + ' stuck. ';
      return admin ? say(held + whyPart(stuck.part), { bad: true, link: { act: 'downloads', text: 'See it in Downloads' } })
        : say(held + stuckTold(stuck.part, false));
    }
    var job = leading(seasons);
    if (job && job.part.state !== 'coming') {
      var name = nameOf(d, job.number);
      var is = thatIs(d, job.number);
      if (isWhole(job)) {
        return copyLine(d, asCopy(job), now, admin);
      }
      if (have && waitsForRoom(job.part)) return say(is + ' waiting for space.');
      if (SEARCHED[job.part.state] && !isLooking(job.part)) {
        return say((have ? name + ': ' : '') + W.told(job.part, admin, now.outage));
      }
      if (job.part.state === 'downloading' && job.part.told) return say((have ? name + ': ' : '') + D().toldAs(job.part.told, admin));
      if (!have) {
        var more = seasons.some(function (s) { return s !== job && !!s.part; });
        return withMail(job.number && more ? name + ' comes first.' : '', mailOf(now, true, !now.item || now.item.mine));
      }
      if (SEARCHED[job.part.state]) return say(is + ' being looked for.' + outageNote(now, admin));
      if (onHold(job.part.state, now.outage)) return say(is + ' on hold.' + outageNote(now, admin));
      if (job.part.state === 'paused') return say(is + ' paused.');
      var one = lone(job);
      var far = job.part.state !== 'downloading' ? ''
        : known(job.part.several) && !known(job.part.left) ? ': ' + Math.floor(job.part.percent) + '%' +
          (known(job.part.minutes) ? ', the next episode in ' + D().time(job.part.minutes) : '')
        : ': ' + (one ? 'episode ' + one.n + ', ' : '') + pill(job.part, now, admin).text.replace(' · ', ', ');
      return say(is + (job.number === 0 ? ' on their way' : ' on its way') + far + '.');
    }
    if (now.copy) return copyLine(d, now.copy, now, admin);
    // In place, and only for Plex to list.
    if (!playing && now.item && now.item.arriving) return withMail('', mailOf(now, true, now.item.mine));
    function get(text, s) { return W.takes(now) ? { act: 'get', text: text, seasons: [s.number] } : null; }
    if (have && fresh) {
      return say(nameOf(d, fresh.number) + ' is out, but not here yet.', { link: get('Get it', fresh) });
    }
    if (have && removed && admin) {
      return say(nameOf(d, removed.number) + ' was deleted by an admin.', { link: get('Get it back', removed) });
    }
    if (!have && can.length > 1) {
      var out = can.filter(function (s) { return s.status !== 'not_out'; }).length;
      var later = soon && soon.airs ? ', and ' + nameOf(d, soon.number) + ' when it comes out on ' + day(soon.airs) : '';
      if (out > 5) return say('It’s a long one, so it starts at the beginning. Get more below.');
      if (out) return say(plural(out, 'season') + ' now' + later + '. Or pick below.');
    }
    if (!have && seasons.every(function (one) { return !one.number || one.refusal === 'removed'; })) {
      return say(admin ? 'An admin deleted this show.' : 'An admin deleted this show, and only an admin can bring it back.');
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
    if (now.lost) return say('Can’t reach mediaman. As it was a moment ago.');
    var playing = W.stand(d, now, admin).mode === 'play';
    var outage = now.outage;
    if (!playing) {
      if (d.in_library && PLEX_SAYS[d.plex_error]) return say(PLEX_SAYS[d.plex_error]);
    }
    if (now.plex) return say(now.plex.note);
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
    // Of a copy in doubt an admin is asked in Downloads, whatever else of the title is here.
    if (now.item && now.item.stuck === 'doubt' && (admin || isStuck(now.item))) {
      return admin ? say(whyStuck(now.item), { bad: true, link: { act: 'downloads', text: 'See it in Downloads' } })
        : say(stuckTold(now.item, false));
    }
    var line = d.kind === 'movie' ? filmLine(d, now, admin, playing, size) : showLine(d, now, admin, playing);
    return playing || !now.item || isListed(now, admin) ? line : askedByOthers(d, now, line);
  };

  /* ── A season's row ── */

  function row(mark, text, more) {
    var r = { mark: mark, pct: null, text: text, bad: false, press: null };
    for (var key in more) r[key] = more[key];
    return r;
  }

  function onHold(state, outage) { return !!outage && outage !== 'unreached' && outage !== 'signedout' && HELD[state] === true; }

  function stuckRow(p, admin, mark, before) {
    if (!admin) return row(mark, before + 'Delayed. ' + stuckTold(p, false));
    return row(mark, before + 'Needs you. ' + whyPart(p), { bad: true, press: { act: 'downloads', text: 'Downloads' } });
  }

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
  function broughtRow(s, admin, now) {
    var p = s.part;
    var one = lone(s);
    var which = one ? 'Episode ' + one.n + ' · ' : '';
    if (isStuck(p)) return stuckRow(p, admin, 'bad', '');
    var held = onHold(p.state, now.outage);
    if (now.setup && SEARCHED[p.state]) return row('wait', 'Not looking yet');
    switch (p.state) {
      case 'downloading':
        return row('dl', which + pill(p, now, admin).text, { pct: come(s, s.all || s.out) });
      case 'almost_ready':
        return row('dl', which + (held ? 'On hold' : 'Nearly there'), { pct: which || known(p.several) ? come(s, s.all || s.out) : 100 });
      case 'queued':
        return row('wait', held ? 'On hold' : 'Up next');
      case 'paused':
        return row('wait', 'Paused');
      case 'waiting_for_space':
        return row('room', held ? 'On hold' : D().space(p) + '. It carries on by itself');
      case 'coming':
        return row('wait', p.day ? 'Out ' + day(p.day, true) : 'Not out yet');
      default:
        if (isLooking(p)) return row('look', 'Looking for a copy');
        if (p.told === 'news_server' || p.asks) return row('wait', 'On hold');
        if (p.told === 'turn') return row('wait', 'Not looked for yet');
        return row('lost', p.state === 'given_up' ? 'Couldn’t find it' : 'Not found yet');
    }
  }

  /* The episodes of a partly held season that are looked for, as a sentence's subject and verb:
   * all that are missing, or where the others are not wanted, how many. */
  function theRest(s) {
    if (!s.stopped) return 'The rest is';
    var n = s.out - s.have - s.stopped;
    return n > 1 ? n + ' more are' : 'One more is';
  }

  /* What is said of the episodes of a partly held season that are not here. */
  function restOf(s, now) {
    var p = s.part;
    var next = s.airs ? 'The next one airs on ' + day(s.airs) : '';
    if (p) {
      if (onHold(p.state, now.outage) || (p.state === 'downloading' && p.told)) return theRest(s) + ' on hold';
      var coming = s.coming || [];
      if (coming.length > 1) return coming.length + ' episodes are coming';
      if (coming.length) return 'Episode ' + coming[0].n + ' is coming' + (known(coming[0].percent) ? ', ' + Math.floor(coming[0].percent) + '%' : '');
      if (p.state === 'downloading') return theRest(s) + ' coming' + (known(p.percent) ? ', ' + Math.floor(p.percent) + '%' : '');
      if (p.state === 'almost_ready') return theRest(s) + ' nearly there';
      if (p.state === 'queued') return theRest(s) + ' up next';
      if (p.state === 'waiting_for_space') return p.making ? 'Making room for the rest' : theRest(s) + ' waiting for space';
      if (p.state === 'paused') return theRest(s) + ' paused';
      if (p.state === 'coming') return next;
      if ((p.told === 'news_server' || p.asks) && !isLooking(p)) return theRest(s) + ' on hold';
      return now.setup ? '' : theRest(s) + ' looked for';
    }
    if (next && s.have >= s.out) return next;
    if (s.checks && s.have >= s.out) return next;
    if (s.stopped && (!s.asked || s.out - s.have <= s.stopped)) return 'The rest isn’t fetched';
    // With no list of downloads what brings it cannot be told, only that it does not move.
    return !s.asked ? next : W.takes(now) ? theRest(s) + ' looked for' : theRest(s) + ' on hold';
  }

  /* *checks* of a season's episodes, beside those it counts, wait for a person to look at their
   * numbers: nothing looks for them. */
  W.season = function (s, admin, now, listed) {
    var r = seasonRow(s, admin, now || {}, listed || {});
    var copy = s.status === 'held' ? W.copyOf(s, admin, now || {}) : '';
    if (copy) r.text += (r.text ? ' · ' : '') + copy;
    if (!s.checks || s.refusal || s.evicted) return r;
    var none = !s.have && !s.all;
    r.text += (r.text ? ' · ' : '') + (none ? s.checks === 1 ? 'Waits for a check' : 'All wait for a check'
      : s.checks + (s.checks === 1 ? ' waits' : ' wait') + ' for a check');
    return r;
  };

  /* Said apart of the episodes the guide lists no longer: the season is whole without them. */
  W.unlisted = function (s, now) {
    if (!s || !now || !s.unlisted || s.refusal || s.evicted) return '';
    var one = s.unlisted === 1;
    var sought = now.setup || !W.takes(now) ? 0 : s.sought;
    return s.unlisted + ' more ' + (one ? 'is' : 'are') + ' no longer in the episode guide.' +
      (sought ? ' mediaman still looks for ' + (one ? 'it' : sought < s.unlisted ? sought + ' of them' : 'them') + '.' : '');
  };

  /* What is said of a copy that is to take the place of the season's; '' where none is. */
  W.copyOf = function (s, admin, now) {
    var copy = now.copy;
    if (!copy || copy.season !== s.number) return '';
    var name = (copy.copy === 'better' ? 'A better copy' : 'Another copy') + (known(copy.episode) ? ' of episode ' + copy.episode : copy.some ? ' of ' + copy.some + ' episodes' : '');
    if (waitsForRoom(copy)) return name + ' waits for space';
    if (copy.stuck === 'doubt') return '';
    if (isStuck(copy)) return name + ' is stuck';
    if (SEARCHED[copy.state]) {
      return isLooking(copy) ? 'Looking for ' + name.charAt(0).toLowerCase() + name.slice(1) : name + ' waits its turn';
    }
    return name + ': ' + ownPill(copy, now, admin);
  };

  function seasonRow(s, admin, now, listed) {
    var checks = s.checks || 0;
    var count = checks ? (s.all || 0) + checks : s.all || s.out || listed.episode_count;
    var episodes = count ? plural(count, 'episode') : '';
    var lead = episodes ? episodes + ' · ' : '';
    function get(text) { return s.askable && W.takes(now) ? { act: 'get', text: text } : null; }

    if (checks && !s.part && !s.have && /^(held|partly_held|asked)$/.test(s.status)) return row('wait', episodes);
    if (checks && s.status === 'held') return row('part', s.have + ' of ' + count + ' here', { pct: s.have / count * 100 });
    if (s.status === 'partly_held') {
      if (!known(s.have)) return row('part', 'Partly here', { press: get('Get') });
      var here = s.have + ' of ' + count + ' here';
      var far = { pct: count ? Math.min(100, come(s, count)) : null };
      if (s.part && isStuck(s.part)) {
        var stuck = stuckRow(s.part, admin, 'part', here + ' · ');
        stuck.pct = far.pct;
        return stuck;
      }
      var rest = restOf(s, now);
      far.press = get('Get');
      return row('part', rest ? here + ' · ' + rest : here, far);
    }
    // All of it is here, and only a file of it is to be replaced.
    if (isWhole(s) && (!isStuck(s.part) || waitsForRoom(s.part))) {
      return row('here', lead + W.copyOf(s, admin, { copy: asCopy(s), outage: now.outage }));
    }
    if (s.part) return broughtRow(s, admin, now);
    if (s.refusal === 'removed') return row('off', 'Deleted by an admin', { press: admin ? get('Get back') : null });
    if (s.refusal === 'leaving') return row('here', lead + 'About to be evicted', { press: admin ? { act: 'keep', text: 'Keep' } : null });
    if (s.refusal === 'not_listed') return row('off', lead + 'Can’t be asked for yet');
    if (s.status === 'held') return row('here', s.airs && s.out ? 'All ' + s.out + ' out so far are here' : episodes || 'Here');
    if (s.evicted) return row('off', s.evicted.said.replace(/\.$/, ''), { press: get('Get back') });
    if (s.status === 'not_out') {
      var when = s.airs ? 'Out ' + day(s.airs, true) : 'Not out yet';
      return s.asked ? row('wait', when) : row('off', when, { press: get('Get it then') });
    }
    if (s.status === 'queued') return row('wait', 'Up next');
    if (s.status === 'downloading') return row('dl', 'Downloading');
    if (s.status === 'waiting_for_space') return row('room', D().space(s) + '. It carries on by itself');
    if (s.status === 'needs_attention') return row('bad', admin ? 'Needs you' : 'Delayed', { bad: admin });
    if (s.status === 'asked') return row('wait', 'Asked for');
    var year = listed.year || (listed.air_date || '').slice(0, 4);
    return row('off', [episodes, year].filter(Boolean).join(' · '), { press: get('Get') });
  }

  /* What every season of a fold has in common: the caller folds only those alike. */
  function ofRun(list, now) {
    var s = list[0];
    if (s.part) {
      if (isStuck(s.part)) return 'Delayed';
      if (s.part.state === 'coming') return 'Not out yet';
      if (s.part.state === 'paused') return 'Paused';
      if (!SEARCHED[s.part.state]) return 'On their way';
      if (now.setup) return 'Not looking yet';
      if (isLooking(s.part)) return 'Looking for a copy';
      return s.part.told === 'news_server' || s.part.asks ? 'On hold' : s.part.told === 'turn' ? 'Not looked for yet' : 'Not found yet';
    }
    if (s.refusal === 'removed') return 'Deleted by an admin';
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

  W.run = function (list, now) {
    now = now || {};
    return { mark: W.season(list[0], false, now).mark, text: ofRun(list, now) };
  };

  W.episode = function (m, s, now) {
    now = now || {};
    if (m.why) return m.why;
    var p = s.part;
    var coming = s.coming || [];
    for (var i = 0; i < coming.length; i++) {
      if (coming[i].n === m.number && known(coming[i].percent)) {
        return Math.floor(coming[i].percent) + '% · ' + (onHold('downloading', now.outage) ? 'on hold' : 'on its way');
      }
    }
    // Of a season nobody asked for, the day it was on says more than that it is not here.
    if (m.state === 'stopped') return s.asked || !m.day ? 'Not fetched' : day(m.day, true);
    if (m.state === 'landed') return 'Nearly there';
    if (m.state === 'check') return 'Waits for a check of its number';
    if (m.state === 'later') return m.day ? 'Out ' + day(m.day, true) : 'Not out yet';
    if (m.state === 'moving') {
      if (onHold('downloading', now.outage)) return 'On hold';
      return p && p.state === 'downloading' && !coming.length ? 'Coming with the season' : 'On its way';
    }
    if (now.setup) return 'Not looking yet';
    if (!W.takes(now)) return 'On hold';
    return p && SEARCHED[p.state] && !isLooking(p) ? 'Wanted' : 'Looking for it';
  };
})();
