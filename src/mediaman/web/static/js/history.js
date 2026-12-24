/**
 * Activity over Watch — everyone's events and plays for an admin, else a person's own, and what
 * came of the requests.
 *
 *  - The first page comes with the pane (#history-data) and the rest by cursor as the reader
 *    nears the end of the pane's scroller, or by a button for the keyboard. An event is listed
 *    once, whatever arrives.
 *  - Search and filters are kept in the pane's place in the address, MM.history.address, which the
 *    shell owns: a new one is a step Back undoes, typing on is not.
 *    `date` is a name (today, yesterday, week, month) or two days, `2026-11-01..2026-11-25`, of the
 *    reader's own zone; the server is asked for the moments they begin and end at,
 *    and for `since` and `until` as an address names them.
 *  - The newest are asked for again each time the pane is shown, and listed only where they are
 *    others than before.
 *  - Only the last question's answer is shown: a slower one before it is dropped.
 *  - Each row is a <details>. Opening one keeps `event=<id>` in the address (a replace, so
 *    Back does not step through every row). What lies below a row slides along with it, and the
 *    edge of its card moves with them; with reduced motion it opens and folds at once.
 *  - Times are shown in the reader's zone; the details copied hold the UTC time too.
 */
(function () {
  'use strict';

  var CLOSE_FALLBACK_MS = 220;
  var TYPING_MS = 180;
  var SLOW_MS = 600;
  var DAY_MS = 864e5;
  var MAX = { title: 1000, user: 300 };
  var KEYS = ['q', 'user', 'action', 'title', 'date', 'since', 'until'];
  var MOMENT = /^[12]\d{3}-\d\d-\d\d(T([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)?)?$/;
  var DATES = { today: 'Today', yesterday: 'Yesterday', week: 'Last 7 days', month: 'Last 30 days' };
  var NAMES = { user: 'User', action: 'Action', title: 'Title', date: 'Date' };
  var ANY = { user: 'Everyone', title: 'Any title', date: 'Any day' };
  var CHIP_ICONS = { user: 'i-users', title: 'i-film', date: 'i-clock' };

  var DISK = '_disk:';
  /* Events of a disk or of the upgrade, not of a title: the line's object is not one to filter by. */
  var NOT_A_TITLE = ['eviction_stopped', 'eviction_limit', 'eviction_allowed', 'eviction_resumed', 'room_asked', 'deletions_called_off'];

  /* What an action is said as, its kind and its icon. */
  var ACTIONS = {
    scanned: ['scanned', 'scan', 'i-rotate-right'],
    scheduled_deletion: ['scheduled the deletion of', 'del', 'i-clock'],
    snoozed: ['kept', 'keep', 'i-lock'],
    kept: ['kept', 'keep', 'i-lock'],
    'protected': ['kept', 'keep', 'i-lock'],
    protected_forever: ['kept forever', 'keep', 'i-lock'],
    kept_show: ['kept the show', 'keep', 'i-lock'],
    unkept: ['stopped keeping', 'unkeep', 'i-xmark'],
    unprotected: ['stopped keeping', 'unkeep', 'i-xmark'],
    removed_show_keep: ['stopped keeping the show', 'unkeep', 'i-xmark'],
    deleted: ['deleted', 'del', 'i-trash-can'],
    copy_given_up: ['stopped waiting for room for a copy of', 'bad', 'i-clock'],
    downloaded: ['asked for', 'ask', 'i-plus'],
    re_downloaded: ['asked for', 'ask', 'i-plus', 'again'],
    download_cancelled: ['cancelled', 'ask', 'i-xmark'],
    copy_chosen: ['chose a copy of', 'ask', 'i-plus'],
    plex_match_mended: ['put right the title Plex had for', 'scan', 'i-check'],
    delete_replaced: ['deleted, for another copy,', 'del', 'i-trash-can'],
    library_disk_unread: ['scanned anyway', 'scan', 'i-rotate-right'],
    evicted: ['evicted', 'evict', 'i-eject'],
    evicted_trial: ['would have evicted', 'evict', 'i-eject'],
    eviction_stopped: ['stopped evicting from', 'del', 'i-triangle-exclamation'],
    eviction_waiting: ['is waiting for space', 'wait', 'i-clock'],
    eviction_limit: ['reached today’s limit on', 'wait', 'i-clock'],
    eviction_allowed: ['allowed', 'keep', 'i-check', function (item) { return 'to be evicted today on ' + item.media_item_id.slice(DISK.length); }],
    eviction_resumed: ['asked mediaman to check', 'keep', 'i-check', 'again'],
    room_asked: ['asked to make room for', 'keep', 'i-check'],
    deletions_called_off: ['called off', 'keep', 'i-clock-rotate-left'],
    delete_failed: ['couldn’t delete', 'bad', 'i-triangle-exclamation'],
    delete_failed_permanent: ['couldn’t delete', 'bad', 'i-triangle-exclamation'],
    delete_refused: ['refused to delete', 'bad', 'i-triangle-exclamation'],
    delete_incomplete: ['did not wholly delete', 'bad', 'i-triangle-exclamation'],
    delete_folders_failed: ['couldn’t clean up the folder of', 'bad', 'i-triangle-exclamation'],
    delete_root_unavailable: ['couldn’t reach the', 'bad', 'i-triangle-exclamation'],
    delete_root_available: ['reached again the', 'scan', 'i-check'],
    delete_awaiting_scan: ['waits to delete', 'scan', 'i-clock'],
    dry_run_skip: ['in a dry run, skipped', 'scan', 'i-rotate-right'],
    media_missing: ['couldn’t find', 'scan', 'i-magnifying-glass'],
    unmonitor_skipped: ['left', 'scan', 'i-rotate-right', 'monitored: the other app may download it again'],
    delete_unmonitored: ['unmonitored', 'scan', 'i-check', 'in the other app once it answered'],
    delete_unlisted: ['found', 'scan', 'i-check', 'no longer in the other app, so it will not download it again'],
    library_left_out: ['did not scan', 'bad', 'i-triangle-exclamation']
  };
  /* What came of a request or a download: its kind and its icon. Its words come with it. */
  var OUTCOMES = {
    came_in: ['download', 'i-download'],
    replaced: ['download', 'i-rotate-right'],
    not_got: ['miss', 'i-xmark'],
    cancelled_yours: ['miss', 'i-xmark'],
    chosen_again: ['ask', 'i-rotate-right']
  };
  /* A security event: what a person did, as a verb. What is not here reads by its label. */
  var DEEDS = {
    'login.success': 'signed in', logout: 'signed out', 'user.created': 'added',
    'user.deleted': 'deleted the user', 'user.role_changed': 'changed a role:',
    'user.email_updated': 'changed an email address', 'user.unlocked': 'unlocked a user',
    'password.changed': 'changed a password', 'password.force_changed': 'changed a password',
    'reauth.granted': 'entered their password again', 'reauth.failed': 'failed to confirm a password',
    'session.revoke_one': 'signed out a device', 'session.revoke_all': 'ended all sessions',
    'settings.write': 'changed settings', 'scan.triggered': 'started a scan',
    'scan.cleared': 'cleared the leaving list', 'library.sync': 'synced the library',
    'newsletter.sent': 'sent the weekly email', 'subscriber.added': 'added a subscriber',
    'subscriber.removed': 'removed a subscriber', 'plex.linked': 'linked Plex',
    'plex.unlinked': 'unlinked Plex', 'plex.link_started': 'began to link Plex',
    'plex.link_failed': 'couldn’t link Plex', 'session.destroy': 'ended a session',
    'user.password_reset': 'reset the password of',
    'tv.app.play': 'played', 'tv.app.keep': 'kept', 'tv.app.request': 'asked for',
    'mcp.play': 'played on a TV via Claude',
    'tv.app.viewer': 'was picked as who is watching', 'tv.play_replaced': 'played over a title on a TV'
  };
  var NAMED = ['user.created', 'user.deleted', 'user.role_changed', 'user.email_updated', 'user.password_reset'];
  /* Filters, by the server's names for them. */
  var FILTER_ICONS = {
    plays: 'i-play', downloads: 'i-download', keeps: 'i-lock', evictions: 'i-eject', deletions: 'i-trash-can', sign_ins: 'i-user',
    people: 'i-users', settings: 'i-gear', scans: 'i-rotate-right', newsletter: 'i-envelope'
  };

  function reduceMotion() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  var el = window.MM.dom.el;

  function button(className, kids, attrs) {
    var b = el('button', className, kids);
    b.setAttribute('type', 'button');
    Object.keys(attrs || {}).forEach(function (k) { b.setAttribute(k, attrs[k]); });
    return b;
  }

  /* The clipboard API needs a secure page; a Mediaman reached over plain http on a
     home network is not one, so fall back to a selected hidden textarea. */
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    return new Promise(function (resolve, reject) {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.className = 'sr-only';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      ta.remove();
      if (ok) resolve(); else reject(new Error('copy failed'));
    });
  }

  function dayStart(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); }
  function shift(d, days) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + days); }
  function localDay(text) {
    var m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(text);
    var d = m && new Date(+m[1], m[2] - 1, +m[3]);
    return d && d.getMonth() === m[2] - 1 ? d : null;
  }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function dayText(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }

  /* The moments a date filter begins and ends at: {since, until}, or null for none that reads. */
  function moments(date, now) {
    var today = dayStart(now);
    var first = null;
    var last = null;
    if (date === 'today') first = today;
    else if (date === 'yesterday') { first = shift(today, -1); last = first; }
    else if (date === 'week') first = shift(today, -6);
    else if (date === 'month') first = shift(today, -29);
    else {
      var ends = String(date).split('..');
      if (ends.length !== 2) return null;
      first = localDay(ends[0]);
      last = localDay(ends[1]);
      if ((ends[0] && !first) || (ends[1] && !last) || !(first || last)) return null;
    }
    var out = {};
    if (first) out.since = first.toISOString();
    if (last) out.until = shift(last, 1).toISOString();
    return out;
  }

  function dateLabel(date) {
    if (DATES[date]) return DATES[date];
    var ends = date.split('..').map(function (t) {
      var d = localDay(t);
      var words = { day: 'numeric', month: 'short' };
      if (d && d.getFullYear() !== new Date().getFullYear()) words.year = 'numeric';
      return d ? d.toLocaleDateString('en-GB', words).replace(' ', '\u00a0') : '';
    });
    if (ends[0] && ends[1]) return ends[0] === ends[1] ? ends[0] : ends[0] + ' – ' + ends[1];
    return ends[0] ? 'From ' + ends[0] : 'Until ' + ends[1];
  }

  /* The day a moment of the address falls on: the one written, or the reader's own. */
  function momentDay(text, isEnd) {
    var at = localDay(text) || new Date(/T.*(Z|[+-]\d\d:\d\d)$/.test(text) ? text : text + 'Z');
    return dayText(isEnd && text.length > 10 ? new Date(at - 1) : at);
  }

  function momentsLabel(since, until) {
    return dateLabel((since && momentDay(since)) + '..' + (until && momentDay(until, true)));
  }

  function start(root, data, group) {
    var MM = window.MM;
    var icon = MM.dom.icon;
    var q = MM.dom.q;
    var tools = q('.hx-tools', root);
    var groupsBox = q('.hx-groups', root);
    var search = q('.hx-search', root);
    var input = q('.hx-search input', root);
    var filtersBox = q('.hx-filters', root);
    var chipsBox = q('.hx-chips', root);
    var sum = q('.hx-sum', root);
    var count = q('.hx-sum span', root);
    var clearAllBtn = q('[data-hist-clear]', root);
    var list = q('.hx-list', root);
    var more = q('.hx-more', root);
    var said = q('[data-hist-said]', root);
    var menu = q('.hx-menu', group);
    var veil = q('.hx-veil', group);

    var people = Object.create(null); // by what stands for them in the address
    data.people.forEach(function (p) { people[p.value] = p; });

    var F = {};            // what is searched and filtered by
    var cursor = null;     // where the next page begins
    var seen = {};         // the ids listed
    var lastRow = null;    // the last event listed
    var opened = null;     // the id of the event the address opens
    var everything = null; // how many events there are unfiltered
    var total = 0;
    var asked = 0;         // numbers each question, so a late answer to an older one is dropped
    var asking = null;     // the question under way
    var listed = '';       // the first page listed, for whether a newer one is another; null where none is
    var loadingMore = false;
    var typed = null;      // the timer of the search being typed
    var typing = false;    // the address's step is already this search's
    var menuOf = null;     // the filter whose menu is open
    var titlesOf = null;   // the last titles to choose from, and the question they answer
    var menuAsked = 0;
    var kindCounts = null; // how many events each kind of event holds, and the question they answer
    var kindsAsked = 0;
    var pageAt = '';       // the page of the list the address names, past the first
    var at = '';           // the address listed
    var scrollEl = null;
    var tuckBy = 0;        // how far the pills and chips tuck up under the search on a phone
    var lastTop = 0;       // where the scroller was, for which way it goes
    var travel = 0;        // how far it has gone that way
    var dayCheck = false;  // a look for the stuck day's head is due at the next frame

    function shown() { return !!(MM.you && MM.you.shown('history')); }
    function scroller() { return MM.you && MM.you.scroller('history'); }

    /* The pane's own keys of the address, as a URLSearchParams. */
    function params() {
      var place = MM.history && MM.history.address;
      var read = place ? place.read() : null;
      if (!read || typeof read === 'string' || read instanceof URLSearchParams) return new URLSearchParams(read || '');
      var p = new URLSearchParams();
      Object.keys(read).forEach(function (k) { if (read[k] != null && read[k] !== '') p.set(k, read[k]); });
      return p;
    }

    function here() { return params().toString(); }

    function go(how) {
      if (MM.history && MM.history.address) MM.history.address.write(address(), how);
      at = here();
    }

    function filtered() { return KEYS.some(function (k) { return !!F[k]; }); }

    /* --- the address --- */

    /* Whether the address's moments include one this page does not read, as the server may have. */
    function readAddress() {
      var unread = false;
      var p = params();
      KEYS.forEach(function (k) {
        var text = p.get(k) || '';
        /* A stored title may begin or end with a tab. */
        F[k] = (k === 'title' ? text.replace(/^ +| +$/g, '') : text.trim()).slice(0, MAX[k] || 200);
      });
      if (!data.admin) F.user = '';
      if (F.date && !moments(F.date, new Date())) F.date = '';
      /* A date named in the address stands for both ends. */
      ['since', 'until'].forEach(function (k) {
        var text = p.get(k) || '';
        F[k] = !F.date && MOMENT.test(text) && localDay(text.slice(0, 10)) && !isNaN(new Date(text)) ? text : '';
        if (text && !F[k]) unread = true;
      });
      opened = p.get('event');
      pageAt = /^[1-9]\d{0,8}$/.test(p.get('page') || '') && p.get('page') !== '1' ? p.get('page') : '';
      return unread;
    }

    /* What the address holds, by key. */
    function address() {
      var p = {};
      KEYS.forEach(function (k) { if (F[k]) p[k] = F[k]; });
      if (pageAt) p.page = pageAt;
      if (opened) p.event = opened;
      return p;
    }

    function query(extra, path) {
      var p = new URLSearchParams();
      ['q', 'user', 'action', 'title', 'since', 'until'].forEach(function (k) { if (F[k]) p.set(k, F[k]); });
      var when = F.date ? moments(F.date, new Date()) : null;
      Object.keys(when || {}).forEach(function (k) { p.set(k, when[k]); });
      Object.keys(extra || {}).forEach(function (k) { p.set(k, extra[k]); });
      var text = p.toString();
      return '/api/history' + (path || '') + (text ? '?' + text : '');
    }

    /* --- a row --- */

    /* A stored title's dot is held by no-break spaces, so a wrapped line never starts or ends on it. */
    function glued(s) { return s.replace(/ \u00b7 /g, '\u00a0\u00b7\u00a0'); }

    /* Text with what is searched for marked in it. */
    function marked(tag, text) {
      var out = document.createElement(tag);
      var find = F.q.toLowerCase();
      var low = text.toLowerCase();
      var at = 0;
      /* A letter whose small form is longer would put every mark after it out of place. */
      if (find && low.length === text.length) {
        for (var i = low.indexOf(find); i >= 0; i = low.indexOf(find, at)) {
          if (i > at) out.appendChild(document.createTextNode(glued(text.slice(at, i))));
          out.appendChild(el('mark', '', text.slice(i, i + find.length)));
          at = i + find.length;
        }
      }
      if (at < text.length || !text) out.appendChild(document.createTextNode(glued(text.slice(at))));
      return out;
    }

    /* A photo is asked for at 3 times the size it is drawn at (phones are 3x), rounded up to one the server keeps. */
    function face(name, url, unsigned, size) {
      var span = el('span', 'avatar');
      span.setAttribute('aria-hidden', 'true');
      if (url) {
        span.className = 'avatar avatar--pic';
        var img = document.createElement('img');
        img.setAttribute('src', url.indexOf('/api/avatars/') === 0 ? url + '&s=' + size : url);
        img.setAttribute('alt', '');
        img.setAttribute('loading', 'lazy');
        img.setAttribute('decoding', 'async');
        img.setAttribute('data-broken-on-error', '');
        span.appendChild(img);
      } else if (!name || unsigned) {
        span.className = 'avatar is-mm';
        span.appendChild(icon(unsigned ? 'i-user' : 'i-gear'));
      } else {
        span.className = 'avatar is-gone';
        span.textContent = name.charAt(0).toUpperCase();
      }
      return span;
    }

    /* A former user's name, unless it is an address. */
    function formerName(name) { return name === '[hidden]' || name.indexOf('@') >= 0 ? '' : name; }

    /* Who a line names. A name typed or an address is never on it. */
    function whoOf(item) {
      var who = item.who;
      if (who.kind === 'account') return { name: who.name };
      if (who.kind === 'former') return { name: formerName(who.name), gone: true };
      if (item.action === 'sec:login.failed') return { name: '', unsigned: true };
      if (/^sec:subscriber\.opted_(out|in)$/.test(item.action)) return { name: 'a subscriber', unsigned: true };
      if (item.action === 'sec:user.unlocked' && item.actor) return { name: 'the command line', unsigned: true };
      return { name: 'mediaman' };
    }

    /* Whom a value of the address stands for, also one no longer among the people. */
    function person(value) {
      return people[value] || { value: value, username: value.replace(/^~former:/, ''), kind: 'former', avatar: null };
    }

    function nameOf(p) {
      if (p.kind !== 'former') return p.username;
      var name = formerName(p.username);
      return name ? name + ' (former)' : 'A former user';
    }

    function faceOf(p) {
      return face(p.kind === 'system' ? '' : p.kind === 'former' ? formerName(p.username) || '?' : p.username, p.avatar, false, 96);
    }

    function deedOf(item) {
      var out = { verb: item.action_label, object: item.line_title, sub: item.summary, kind: 'scan', icon: 'i-gear' };
      var act = ACTIONS[item.action];
      if ('before' in item) {
        var came = OUTCOMES[item.action] || ['miss', 'i-xmark'];
        out.verb = item.before;
        out.after = item.after;
        out.kind = came[0];
        out.icon = came[1];
        out.whole = true;
      } else if (item.action === 'play') {
        var eps = item.episodes || [];
        var several = eps.length > 1;
        out.verb = item.finished || several ? 'finished' : 'started';
        if (several) out.verb = (item.finished ? 'watched ' : 'started ') + eps.length + ' episodes of';
        var facts = item.media_type === 'movie' ? ['Movie', item.year] : [];
        if (item.summary) facts.push(item.summary);
        if (item.finished && !several) facts.push(item.runtime_text);
        out.sub = facts.filter(Boolean).join('\u00a0\u00b7\u00a0');
        out.kind = 'play';
        out.icon = item.finished ? 'i-check' : 'i-play';
      } else if (item.is_security) {
        var event = item.action.slice(4);
        var deed = DEEDS[event];
        out.kind = /^(login|logout|session|password|reauth)/.test(event) ? 'sign' : 'people';
        out.icon = out.kind === 'sign' ? 'i-user' : /^(user|subscriber)/.test(event) ? 'i-users'
          : /^newsletter/.test(event) ? 'i-envelope' : /^(scan|library)/.test(event) ? 'i-rotate-right'
            : /^plex/.test(event) ? 'i-plug' : 'i-gear';
        if (/failed|throttled|rate_limited/.test(event)) { out.kind = 'bad'; out.icon = 'i-triangle-exclamation'; }
        out.verb = deed || '';
        out.object = '';
        if (event === 'newsletter.sent') {
          var sent = /^(\d+) sent$/.exec(out.sub);
          if (sent) out.sub = 'To ' + sent[1] + (sent[1] === '1' ? ' person' : ' people');
        }
        if (!deed) out.label = item.line_title;
        else if (NAMED.indexOf(event) >= 0 && item.summary) { out.object = item.summary; out.sub = ''; }
        var role = event === 'user.created' && /^(.*) \((\w+)\)$/.exec(item.summary);
        if (role) { out.object = role[1]; out.after = 'as ' + (/^[aeiou]/.test(role[2]) ? 'an ' : 'a ') + role[2]; }
      } else if (act) {
        out.verb = act[0];
        out.kind = act[1];
        if (item.space_impact && out.sub === item.space_impact) out.sub = out.sub.replace(' ', '\u00a0') + ' freed';
        out.icon = act[2];
        out.after = typeof act[3] === 'function' ? act[3](item) : act[3];
        // What went because a person pressed for it is their doing.
        if (item.action === 'evicted' && item.who.kind !== 'system') { out.verb = 'removed'; out.icon = 'i-trash-can'; }
        if (/^(downloaded|download_cancelled)$/.test(item.action) && / copy of$/.test(item.action_label)) out.verb = item.action_label;
        if (item.action.indexOf('delete_root') === 0) out.object = 'delete folder';
        if (item.action === 'eviction_resumed' && item.detail === 'trusted') out.verb = 'can evict from';
        if (item.action === 'eviction_waiting') {
          // A download waiting is the line's subject; a disk waiting is one mediaman keeps room on.
          if (/^for:/.test(item.detail)) out.bare = true;
          else out.verb = 'is waiting for space on';
        }
      }
      return out;
    }

    function cap(text) { return text.charAt(0).toUpperCase() + text.slice(1); }

    function lineOf(item, what) {
      var line = el('span', 'hx-l1');
      var who = whoOf(item);
      function put(node) {
        if (line.childNodes.length) line.appendChild(document.createTextNode(' '));
        line.appendChild(node);
      }
      if (item.action === 'sec:login.failed') {
        put(marked('span', 'Sign-in failed for'));
        put(people[item.actor] && people[item.actor].kind === 'account' ? marked('b', item.actor) : marked('span', 'an unknown name'));
        return line;
      }
      if (what.whole) {
        if (what.verb) put(marked('span', what.verb));
        put(marked('b', what.object));
        if (what.after) put(marked('span', what.after));
        return line;
      }
      if (what.bare) {
        put(marked('b', what.object));
        put(marked('span', what.verb));
        return line;
      }
      if (data.admin) {
        put(marked('b', who.name || 'A former user'));
        if (who.gone && who.name) put(el('span', '', '(former user)'));
      }
      if (what.label) put(marked(data.admin ? 'span' : 'b', data.admin ? '· ' + what.label : what.label));
      else if (what.verb) put(marked(data.admin || what.object ? 'span' : 'b', data.admin ? what.verb : cap(what.verb)));
      if (what.object) put(marked('b', what.object));
      if (what.after) put(marked('span', what.after));
      return line;
    }

    function timeField(item) {
      for (var i = 0; i < item.fields.length; i++) if (item.fields[i].at) return item.fields[i];
      return null;
    }

    function momentOf(item) {
      var field = timeField(item);
      var at = new Date(field ? field.at : NaN);
      return isNaN(at) ? null : at;
    }

    function clock(at) { return at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }

    function fullTime(at) {
      return at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }).replace(' ', '\u00a0') + ', ' +
        at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    }

    function hasTitle(item) {
      return !item.is_security && item.line_title && item.line_title !== 'Unknown' &&
        ['library_left_out', 'library_disk_unread'].indexOf(item.action) === -1 && item.action.indexOf('delete_root') !== 0 &&
        NOT_A_TITLE.indexOf(item.action) === -1 && !(item.action === 'eviction_waiting' && !/^for:/.test(item.detail));
    }

    function rowOf(item) {
      var what = deedOf(item);
      var who = whoOf(item);
      var at = momentOf(item);
      var row = el('details', 'hist');
      row.setAttribute('data-event', item.id);

      var act = el('span', 'hx-act hx-act--' + what.kind, icon(what.icon));
      var msg = el('span', 'hist-msg', lineOf(item, what));
      if (what.sub) {
        var sub = marked('span', what.sub);
        sub.className = 'hx-l2' + (what.kind === 'bad' ? ' is-bad' : '');
        msg.appendChild(sub);
      }
      var time = el(at ? 'time' : 'span', 'hist-date', at ? clock(at) : String(item.created_at).slice(0, 16));
      if (at) {
        time.setAttribute('datetime', at.toISOString());
        time.setAttribute('title', fullTime(at) + ' (' + timeField(item).value + ')');
      }
      row.appendChild(el('summary', 'hist-sum', [
        el('span', 'hx-who', [face(item.who.kind === 'system' ? '' : who.name || '?', item.avatar, who.unsigned, 224), act]),
        msg, time, el('span', 'hist-chev', icon('i-chevron-down'))
      ]));

      var fields = el('dl', 'hist-fields');
      item.fields.forEach(function (f) {
        if (f.empty) return;
        var moment = f.at ? new Date(f.at) : NaN;
        var dd = el('dd', '', f.key === 'record' ? el('code', 'hx-rec', f.value) : isNaN(moment) ? f.value : fullTime(moment));
        if (!isNaN(moment)) dd.setAttribute('title', f.value);
        if (item.progress && f.key === 'progress') {
          var done = el('i');
          done.style.width = Math.round(item.progress.fraction * 100) + '%';
          dd.appendChild(el('span', 'hx-bar', done));
        }
        fields.appendChild(el('div', 'hist-field', [el('dt', '', f.label), dd]));
      });
      var acts = el('div', 'hx-acts', button('btn btn--ghost btn--sm', 'Copy details', { 'data-hist-copy': '' }));
      if (hasTitle(item)) acts.appendChild(button('btn btn--ghost btn--sm', 'Only this title', { 'data-title': item.line_title }));
      if (data.admin && item.who.kind !== 'system' && who.name) {
        acts.appendChild(button('btn btn--ghost btn--sm', 'Only ' + (who.name.length > 22 ? 'this user' : who.name), { 'data-user': item.who.value }));
      }
      row.appendChild(el('div', 'hist-body', [fields, acts]));
      return row;
    }

    /* --- the list --- */

    function dayName(at) {
      if (!at) return ['Day not known', ''];
      var now = new Date();
      var gap = Math.round((dayStart(now) - dayStart(at)) / DAY_MS);
      var words = { weekday: 'long', day: 'numeric', month: 'long' };
      if (at.getFullYear() !== now.getFullYear()) words.year = 'numeric';
      var text = at.toLocaleDateString('en-GB', words).replace(',', '').replace(/(\d) (?=[A-Za-z])/, '$1\u00a0');
      return gap === 0 ? ['Today', text] : gap === 1 ? ['Yesterday', text] : [text, ''];
    }

    /* Lists those of the items that are not listed yet, and answers their rows. */
    function put(items) {
      var rows = [];
      var before = list.lastElementChild;
      items.forEach(function (item) {
        var id = String(item.id);
        if (Object.prototype.hasOwnProperty.call(seen, id)) return;
        seen[id] = true;
        lastRow = item;
        var name = dayName(momentOf(item));
        var day = list.lastElementChild;
        if (!day || day.getAttribute('data-day') !== name.join('|')) {
          var h = el('h2', 'hx-day__h', name[0]);
          if (name[1]) h.appendChild(el('small', '', name[1]));
          day = el('section', 'hx-day hx-in', [el('div', 'hx-day__top', h), el('div', 'card card--bordered card--hist hx-card')]);
          day.setAttribute('data-day', name.join('|'));
          list.appendChild(day);
        }
        var row = rowOf(item);
        if (day === before) row.classList.add('hx-in');
        day.lastElementChild.appendChild(row);
        rows.push(row);
      });
      return rows;
    }

    function skelRows(n) {
      var card = el('div', 'card card--bordered hx-card');
      card.setAttribute('aria-hidden', 'true');
      for (var i = 0; i < n; i++) {
        var lines = el('div', '', [el('i', 'skel'), el('i', 'skel')]);
        lines.children[0].style.width = '46%';
        lines.children[1].style.width = '28%';
        card.appendChild(el('div', 'hx-skel', [el('span', 'skel'), lines, el('span', 'skel')]));
      }
      return card;
    }

    function empty(node) { node.textContent = ''; }

    function foot() {
      empty(more);
      if (cursor) {
        more.appendChild(skelRows(3));
        more.appendChild(button('btn btn--secondary btn--sm hx-more__btn', 'Show earlier events', { 'data-hist-more': '' }));
        return;
      }
      if (!lastRow) return;
      var at = momentOf(lastRow);
      more.appendChild(el('p', 'hx-end', filtered() || !at ? 'That is every match.' : dayName(at)[0] === 'Today' ? 'That is everything.' : 'That is everything, back to ' +
        MM.dom.day(at) + '.'));
    }

    function countText() {
      if (!total) return '';
      var n = total.toLocaleString('en-GB');
      var of = filtered() && everything !== null && everything >= total;
      if (of) n += ' of ' + everything.toLocaleString('en-GB');
      return n + ' event' + ((of ? everything : total) === 1 ? '' : 's');
    }

    function box(iconEl, title, text, label, attr) {
      var kids = [el('div', 'empty-ico', iconEl), el('h3', '', title), el('p', '', text)];
      if (label) {
        var attrs = {};
        attrs[attr] = '';
        kids.push(button('btn btn--secondary', label, attrs));
      }
      return el('div', 'empty hx-in', kids);
    }

    function words() {
      var w = [];
      if (F.q) w.push('“' + F.q + '”');
      if (F.user) w.push(nameOf(person(F.user)));
      if (F.action) w.push(actionLabel(F.action).toLowerCase());
      if (F.title) w.push('“' + F.title + '”');
      if (F.since || F.until) w.push(momentsLabel(F.since, F.until));
      if (F.date) w.push(DATES[F.date] ? DATES[F.date].toLowerCase() : dateLabel(F.date));
      return w.join(', ');
    }

    /* The search, the filters and the count go when there is nothing to search. */
    function showTools(on) {
      tools.hidden = !on;
      sum.hidden = !on;
    }

    /* The count stands on the first day's line, and waits among the filters while there is none. */
    function placeSum() {
      var top = q('.hx-day__top', list);
      if (sum.parentNode !== (top || filtersBox)) (top || filtersBox).appendChild(sum);
    }

    function emptyList() {
      filtersBox.appendChild(sum);
      empty(list);
      seen = {};
      lastRow = null;
    }

    /* The way to the newest events, when the list begins at a later page than the first. */
    function linkNewest(page) {
      var link = q('.hx-newest', root);
      if (link) link.remove();
      if (!(page > 1)) return;
      sum.appendChild(button('hx-newest', 'Show the newest', { 'data-hist-newest': '' }));
    }

    function signOf(items) {
      return items.map(function (i) { return i.id + ' ' + i.created_at + ' ' + i.summary; }).join('|');
    }

    /* The newest again, in silence: a reader further down, or in a row, is left where they are. */
    function freshen() {
      function read() { return scrollEl.scrollTop > 100 || !!q('.hist[open]', list) || list.contains(document.activeElement); }
      if (asking || opened || pageAt || !scrollEl || read()) return;
      var me = ask();
      MM.api.get(query(), { signal: me.signal }).then(function (res) {
        if (me.n !== asked) return;
        asking = null;
        if (signOf(res.items) !== listed && !read()) show({ items: res.items, cursor: res.next_cursor, total: res.total, page: res.page });
        else near();
      }, function () { if (me.n === asked) asking = null; });
    }

    function show(page) {
      emptyList();
      listed = signOf(page.items);
      cursor = page.cursor;
      total = page.total || 0;
      if (!filtered()) everything = total;
      list.classList.remove('is-old');
      list.removeAttribute('aria-busy');
      sum.classList.remove('is-waiting');
      var rows = put(page.items);
      var none = !rows.length;
      showTools(filtered() || !none);
      clearAllBtn.hidden = none || !filtered();
      MM.dom.setText(count, countText());
      foot();
      if (none && filtered()) {
        list.appendChild(box(icon('i-magnifying-glass'), 'Nothing matches', 'No event fits ' + words() + '.', 'Clear search and filters', 'data-hist-clear'));
        said.textContent = 'Nothing matches';
      } else if (none) {
        list.appendChild(box(icon('i-clock-rotate-left'), 'No activity yet', data.admin
          ? 'What people play, download and keep, and what mediaman does by itself, will show here.'
          : 'What you play, download and keep will show here.'));
      } else {
        said.textContent = '';
      }
      var row = opened && MM.dom.findByAttr(list, 'data-event', opened);
      if (row) {
        row.setAttribute('open', '');
        if (row.scrollIntoView) row.scrollIntoView({ block: 'center', behavior: 'auto' });
      } else if (opened) {
        opened = null;
        go('replace');
      }
      /* A page past the end is shown as the last; the address says so too. */
      if (page.page && !opened && String(page.page) !== (pageAt || '1')) {
        pageAt = page.page > 1 ? String(page.page) : '';
        go('replace');
      }
      linkNewest(page.page);
      placeSum();
      if (!none || filtered()) askKinds();
      near();
    }

    function skeleton() {
      emptyList();
      listed = null;
      empty(more);
      list.classList.remove('is-old');
      list.setAttribute('aria-busy', 'true');
      sum.classList.add('is-waiting');
      var bar = el('i', 'skel');
      list.appendChild(el('section', 'hx-day', [el('div', 'hx-day__top', el('div', 'hx-day__h', bar)), skelRows(8)]));
    }

    function failed() {
      emptyList();
      listed = null;
      empty(more);
      cursor = null;
      list.classList.remove('is-old');
      list.removeAttribute('aria-busy');
      sum.classList.add('is-waiting');
      var node = box(icon('i-triangle-exclamation'), 'Activity did not load', 'Couldn’t reach mediaman. Nothing is lost.', 'Try again', 'data-hist-retry');
      node.setAttribute('role', 'alert');
      list.appendChild(node);
    }

    function ask() {
      asked += 1;
      loadingMore = false;
      if (asking) asking.abort();
      asking = new window.AbortController();
      return { n: asked, signal: asking.signal };
    }

    function load(now) {
      var me = ask();
      var slow = null;
      cursor = null;
      linkNewest(1);
      if (now) skeleton();
      else {
        list.classList.add('is-old');
        slow = window.setTimeout(function () { if (me.n === asked) skeleton(); }, SLOW_MS);
      }
      var extra = opened ? { event: opened } : pageAt ? { page: pageAt } : {};
      return MM.api.get(query(extra), { signal: me.signal }).then(function (res) {
        window.clearTimeout(slow);
        if (me.n !== asked) return;
        asking = null;
        show({ items: res.items, cursor: res.next_cursor, total: res.total, page: res.page });
        tellEverything();
      }, function () {
        window.clearTimeout(slow);
        if (me.n !== asked) return;
        asking = null;
        failed();
      });
    }

    /* The button goes, so its focus waits on the list and then takes what came. */
    function retry() {
      list.focus({ preventScroll: true });
      load(true).then(function () {
        var next = q('.hist-sum', list) || q('button', list);
        if (document.activeElement === list && next) next.focus({ preventScroll: true });
      });
    }

    /* How many there are in all, for "12 of 340": asked once, and never waited for. */
    function tellEverything() {
      if (everything !== null || !filtered() || !total) return;
      MM.api.get('/api/history?per_page=1').then(function (res) {
        if (everything === null) everything = res.total;
        MM.dom.setText(count, countText());
      }, function () {});
    }

    function loadMore(byHand) {
      if (loadingMore || !cursor || q('.hx-fail', more)) return;
      var me = ask();
      loadingMore = true;
      MM.api.get(query({ cursor: cursor }), { signal: me.signal }).then(function (res) {
        if (me.n !== asked) return;
        asking = null;
        loadingMore = false;
        /* A cursor that does not move on would be asked for without end. */
        cursor = res.next_cursor === cursor ? null : res.next_cursor;
        var rows = put(res.items);
        var held = more.contains(document.activeElement);
        foot();
        if (rows.length) said.textContent = rows.length + ' more event' + (rows.length === 1 ? '' : 's') + (cursor ? '' : ', the last');
        var sums = MM.dom.qa('.hist-sum', list);
        var next = rows.length ? rows[0].querySelector('.hist-sum') : sums[sums.length - 1];
        if ((byHand || held) && next) next.focus({ preventScroll: !byHand });
        near();
      }, function () {
        if (me.n !== asked) return;
        asking = null;
        loadingMore = false;
        var held = more.contains(document.activeElement);
        empty(more);
        var fail = el('div', 'hx-fail', [el('span', '', 'The earlier events did not load.'),
          button('btn btn--secondary btn--sm', 'Try again', { 'data-hist-more': '' })]);
        fail.setAttribute('role', 'alert');
        more.appendChild(fail);
        if (held) q('button', fail).focus({ preventScroll: true });
      });
    }

    function near() {
      // Put away, nothing has a place: the end would always seem near.
      if (!shown()) return;
      var sc = scroller();
      var bottom = sc ? sc.getBoundingClientRect().bottom : window.innerHeight;
      if (cursor && more.getBoundingClientRect().top < bottom + 300) loadMore(false);
    }

    // What the keyboard brings into view clears the tools, however many lines their pills take;
    // the days' heads stick under them, and on a phone the pills and chips tuck up by --hx-fold.
    if (window.ResizeObserver) {
      var view = root.closest('.you-view');
      var formLine = q('.hx-line', root);
      if (view) {
        new window.ResizeObserver(function () {
          tuckBy = Math.max(0, filtersBox.offsetTop + filtersBox.offsetHeight - formLine.offsetTop - formLine.offsetHeight);
          view.style.setProperty('--hx-tools', tools.offsetHeight + 'px');
          view.style.setProperty('--hx-fold', tuckBy + 'px');
        }).observe(tools);
      }
    }

    function tuck(on) { tools.classList.toggle('is-tucked', on); }

    /* On a phone, going down tucks the pills and chips under the search and going up brings them
       back. Only once the list has passed under where they stood, so tucking leaves no gap. */
    function tuckFor(top) {
      var deep = tuckBy > 0 && top >= tuckBy && window.innerWidth < 700;
      var way = top - lastTop;
      travel = way * travel > 0 ? travel + way : way;
      lastTop = top;
      if (!deep) tuck(false);
      else if (travel > 8 && !menuOf && !(filtersBox.contains(document.activeElement) || groupsBox.contains(document.activeElement))) tuck(true);
      else if (travel < -32) tuck(false);
    }

    /* The day whose head is stuck under the tools draws the hairline in their place; pushed up by
       the next day's, it slides under them. */
    function markDay() {
      dayCheck = false;
      var heads = MM.dom.qa('.hx-day__top', list);
      var stuck = null;
      var line = 0;
      if (scrollEl && heads.length) {
        line = scrollEl.getBoundingClientRect().top + parseFloat(window.getComputedStyle(heads[0]).top) + 0.5;
        for (var i = 0; i < heads.length && heads[i].getBoundingClientRect().top <= line; i++) stuck = heads[i];
      }
      heads.forEach(function (h) {
        h.classList.toggle('is-stuck', h === stuck);
        h.classList.toggle('is-pushed', h === stuck && h.getBoundingClientRect().top < line - 1);
      });
      tools.classList.toggle('has-day', !!stuck);
    }

    function onScroll() {
      var top = scrollEl.scrollTop;
      tools.classList.toggle('is-stuck', top > 0);
      tuckFor(top);
      if (!dayCheck) {
        dayCheck = true;
        window.requestAnimationFrame(markDay);
      }
      near();
    }

    /* The keyboard on a tucked pill or chip brings them back. */
    tools.addEventListener('focusin', function (e) {
      if (filtersBox.contains(e.target) || groupsBox.contains(e.target)) tuck(false);
    });

    /* A mouse's wheel moves the one row of kinds sideways, until its end. */
    groupsBox.addEventListener('wheel', function (e) {
      var room = groupsBox.scrollWidth - groupsBox.clientWidth;
      if (!room || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
      var to = Math.max(0, Math.min(room, groupsBox.scrollLeft + e.deltaY));
      if (to === groupsBox.scrollLeft) return;
      e.preventDefault();
      groupsBox.scrollLeft = to;
    }, { passive: false });

    /* With a mouse, arrows at the row's ends show there are more kinds past its fade, and page to
       them. Like the poster rows' arrows they are out of the Tab order: Tab walks the pills. */
    var kindArrows = ['prev', 'next'].map(function (way) {
      var b = button('hx-kinds-arrow hx-kinds-arrow--' + way, icon(way === 'prev' ? 'i-chevron-left' : 'i-chevron-right'),
        { 'aria-hidden': 'true', tabindex: '-1', title: way === 'prev' ? 'Previous' : 'Next' });
      // A press leaves focus where it was, so a button that hides at the row's end never holds it.
      b.addEventListener('mousedown', function (e) { e.preventDefault(); });
      b.addEventListener('click', function () {
        var by = Math.round(groupsBox.clientWidth * 0.7) * (way === 'prev' ? -1 : 1);
        groupsBox.scrollBy({ left: by, behavior: reduceMotion() ? 'auto' : 'smooth' });
      });
      return b;
    });
    kindArrows.forEach(function (b) { tools.insertBefore(b, filtersBox); });

    function kindEnds() {
      var room = groupsBox.scrollWidth - groupsBox.clientWidth;
      tools.style.setProperty('--hx-kinds', groupsBox.offsetTop + 'px');
      groupsBox.classList.toggle('has-prev', groupsBox.scrollLeft > 2);
      groupsBox.classList.toggle('has-next', groupsBox.scrollLeft < room - 2);
    }
    groupsBox.addEventListener('scroll', kindEnds, { passive: true });
    if (window.ResizeObserver) new window.ResizeObserver(kindEnds).observe(groupsBox);

    /* The pane's scroller may come only once it is shown. */
    function bindScroll() {
      var sc = scroller();
      if (!sc || sc === scrollEl) return;
      if (scrollEl) scrollEl.removeEventListener('scroll', onScroll);
      scrollEl = sc;
      sc.addEventListener('scroll', onScroll, { passive: true });
    }

    /* --- search and filters --- */

    function actionLabel(value) {
      for (var i = 0; i < data.actions.length; i++) if (data.actions[i][0] === value) return data.actions[i][1];
      if (value === data.filters.action) return cap(data.filterLabel);
      return cap(value.replace(/_/g, ' '));
    }

    function chipLabel(k) {
      if (k === 'date' && (F.since || F.until)) return momentsLabel(F.since, F.until);
      if (!F[k]) return '';
      if (k === 'user') return nameOf(person(F.user));
      return k === 'action' ? actionLabel(F[k]) : k === 'date' ? dateLabel(F[k]) : F[k];
    }

    /* The kinds of event as a row of pills, one pressed: All, or the kind chosen. */
    function groupPills() {
      var had = document.activeElement && groupsBox.contains(document.activeElement);
      var kinds = [['', 'All']].concat(data.actions);
      var known = kinds.some(function (a) { return a[0] === F.action; });
      if (!known) kinds.splice(1, 0, [F.action, actionLabel(F.action)]);
      // Emptied, the row would fall back to its start; drawn again, it stays where it was.
      var left = groupsBox.scrollLeft;
      empty(groupsBox);
      kinds.forEach(function (a) {
        var pill = button('hx-group', a[1], { 'data-group': a[0], 'aria-pressed': String(a[0] === F.action) });
        if (a[0]) pill.appendChild(el('small'));
        groupsBox.appendChild(pill);
      });
      groupsBox.scrollLeft = left;
      fillKinds();
      kindEnds();
      // Counts still to come widen the pills: the row moves once, as they come.
      if (counted()) showPicked(true);
      if (had) focusChip('action');
    }

    /* The kind chosen comes fully into view, clear of the row's fade and of the arrow over it. */
    function showPicked(glide) {
      var pill = MM.dom.findByAttr(groupsBox, 'aria-pressed', 'true');
      if (!pill || !shown()) return;
      var box = groupsBox.getBoundingClientRect();
      var at = pill.getBoundingClientRect();
      // As the CSS's --hx-fade-l/-r: 76px where the mouse's arrows show, 16-20px where they do not.
      var clear = kindArrows[0].offsetWidth ? 76 : 20;
      var by = at.left < box.left + clear ? Math.max(at.left - box.left - clear, -groupsBox.scrollLeft)
        : at.right > box.right - clear ? at.right - box.right + clear : 0;
      if (by) groupsBox.scrollBy({ left: Math.round(by), behavior: glide && !reduceMotion() ? 'smooth' : 'auto' });
    }

    function counted() { return !!kindCounts && kindCounts.question === query(); }

    function fillKinds() {
      if (!counted()) return;
      kindCounts.options.forEach(function (o) {
        var pill = MM.dom.findByAttr(groupsBox, 'data-group', o.value);
        var small = pill && pill.querySelector('small');
        if (!small) return;
        // A kind with none says no count, so the row stays short enough to fit.
        small.textContent = o.count ? o.count.toLocaleString('en-GB') : '';
        if (o.count) pill.setAttribute('aria-label', o.label + ': ' + small.textContent);
        else pill.removeAttribute('aria-label');
      });
      kindEnds();
    }

    /* The count of each kind of event under the other filters, for its pill. */
    function askKinds() {
      var question = query();
      var me = ++kindsAsked;
      MM.api.get(query({ menu: 'action' }, '/menu')).then(function (res) {
        if (me !== kindsAsked) return;
        kindCounts = { question: question, options: res.options };
        fillKinds();
        showPicked(true);
      }, function () {
        if (me === kindsAsked) showPicked(true);
      });
    }

    function chips() {
      var had = document.activeElement && document.activeElement.getAttribute ? document.activeElement.getAttribute('data-menu') : null;
      groupPills();
      empty(chipsBox);
      ['user', 'title', 'date'].forEach(function (k) {
        if (k === 'user' && !data.admin) return;
        var label = chipLabel(k);
        var open = button('hx-chip__open', [], {
          'data-menu': k, 'aria-haspopup': 'dialog', 'aria-expanded': 'false', 'aria-label': NAMES[k] + (label ? ': ' + label : '')
        });
        open.appendChild(k === 'user' && F.user ? faceOf(person(F.user)) : icon(CHIP_ICONS[k]));
        open.appendChild(el('span', '', label || ANY[k]));
        open.appendChild(icon('i-chevron-down'));
        var chip = el('span', 'hx-chip' + (label ? ' is-set' : ''), open);
        if (label) chip.appendChild(button('hx-chip__clear', icon('i-xmark'), { 'data-clear': k, 'aria-label': 'Clear ' + NAMES[k].toLowerCase() }));
        chipsBox.appendChild(chip);
      });
      if (had) focusChip(had);
      input.setAttribute('placeholder', window.innerWidth < 400 ? 'Search activity' : data.admin ? 'Search people, titles and events' : 'Search your activity');
      search.classList.toggle('has-q', !!input.value);
    }

    function focusChip(k) {
      var b = k === 'action' ? MM.dom.findByAttr(groupsBox, 'aria-pressed', 'true') : MM.dom.findByAttr(chipsBox, 'data-menu', k);
      if (b) b.focus({ preventScroll: true });
    }

    /* The list's top, under the tools, when the reader is further down. */
    function toTop() {
      var sc = scroller();
      var away = list.getBoundingClientRect().top - tools.getBoundingClientRect().bottom;
      if (sc && away < 0) sc.scrollTo({ top: sc.scrollTop + away });
    }

    /* A change of what is asked for: the address's next step, unless it goes on from the one there is. */
    function change(sameStep) {
      window.clearTimeout(typed);
      typed = null;
      opened = null;
      pageAt = '';
      go(sameStep ? 'replace' : 'push');
      chips();
      toTop();
      load(false);
    }

    function choose(k, value) {
      typing = false;
      F[k] = value;
      if (k === 'date') { F.since = ''; F.until = ''; }
      closeMenu(true);
      change(false);
      focusChip(k);
    }

    function clearAll() {
      typing = false;
      KEYS.forEach(function (k) { F[k] = ''; });
      input.value = '';
      change(false);
      input.focus({ preventScroll: true });
    }

    function searchNow() {
      window.clearTimeout(typed);
      typed = null;
      var text = input.value.trim().slice(0, 200);
      if (text === F.q) return;
      F.q = text;
      change(typing);
      typing = true;
    }

    /* --- a filter's menu --- */

    /* The filter's menu is a sheet, as the styles have it. */
    function phone() { return window.innerWidth < 700 || window.innerHeight < 520; }

    function option(k, value, kids) {
      var o = button('hx-opt', kids, { role: 'menuitemradio', 'aria-checked': String(F[k] === value), 'data-k': k, 'data-v': value });
      o.appendChild(icon('i-check', 'tick'));
      return o;
    }

    function countOf(n) {
      var small = el('small');
      if (n != null) small.textContent = n.toLocaleString('en-GB');
      return small;
    }

    function userOptions() {
      return data.people.map(function (p) {
        var you = p.kind === 'account' && p.username === data.me ? ' (you)' : '';
        return option('user', p.value, [faceOf(p), el('span', 'n', nameOf(p) + you), countOf()]);
      });
    }

    function actionOptions() {
      return data.actions.map(function (a) {
        return option('action', a[0], [el('span', 'k', icon(FILTER_ICONS[a[0]] || 'i-gear')), el('span', 'n', a[1]), countOf()]);
      });
    }

    /* A menu's choices with their counts, unless another menu was opened since. */
    function askMenu(k, extra, then, fail) {
      menuAsked += 1;
      var me = menuAsked;
      var ifStill = function (fn) {
        return function (res) { if (me === menuAsked && menuOf === k) fn(res); };
      };
      MM.api.get(query(Object.assign({ menu: k }, extra), '/menu')).then(ifStill(then), ifStill(fail || function () {}));
    }

    /* The choices stand already: only their counts are new. */
    function fillCounts(k, scroll) {
      askMenu(k, {}, function (res) {
        res.options.forEach(function (o) {
          var row = MM.dom.findByAttr(scroll, 'data-v', o.value);
          if (!row) return;
          var small = row.querySelector('small');
          small.textContent = o.count.toLocaleString('en-GB');
          small.classList.add('hx-in');
        });
      });
    }

    /* The titles with the most events, of those the text typed is in: at once of those this menu
       has had, then of all. */
    function titleMenu(scroll, field) {
      var none = el('p', 'hx-none');
      var known = titlesOf && titlesOf.question === query() ? titlesOf.options : [];
      var wait = null;
      none.setAttribute('role', 'status');

      function rows() { return MM.dom.qa('.hx-opt', scroll); }

      function show(options) {
        var active = document.activeElement;
        var at = active && scroll.contains(active) ? active.getAttribute('data-v') : null;
        var top = scroll.scrollTop;
        empty(scroll);
        options.forEach(function (o) {
          scroll.appendChild(option('title', o.value, [el('span', 'n', o.label), countOf(o.count)]));
        });
        scroll.appendChild(none);
        none.hidden = true;
        scroll.scrollTop = top;
        var same = at && MM.dom.findByAttr(scroll, 'data-v', at);
        if (same) same.focus({ preventScroll: true });
        else if (at) field.focus({ preventScroll: true });
      }

      function say(text) {
        none.textContent = text;
        none.hidden = !text;
      }

      function keep(options) {
        options.forEach(function (o) {
          if (!known.some(function (k) { return k.value === o.value; })) known = known.concat(o);
        });
      }

      function failed(byHand) {
        MM.dom.qa('.hx-opt-skel', scroll).forEach(function (s) { s.remove(); });
        say('The titles did not load.');
        var again = button('btn btn--secondary btn--sm', 'Try again', { 'data-titles-retry': '' });
        none.appendChild(again);
        if (byHand) again.focus({ preventScroll: true });
      }

      function look(byHand) {
        var find = field.value.trim().slice(0, 200);
        var low = find.toLowerCase();
        var ask = function () {
          if (!scroll.isConnected) return;
          askMenu('title', find ? { find: find } : {}, function (res) {
            var held = byHand && none.contains(document.activeElement);
            if (!find) {
              titlesOf = { question: query(), options: res.options };
              known = res.options;
            }
            keep(res.options);
            show(res.options);
            say(res.options.length ? (res.more ? 'These have the most events. Type to find others.' : '') : find ? 'No title by that name.' : 'No titles yet.');
            if (held) (q('.hx-opt', scroll) || menu).focus({ preventScroll: true });
          }, function () { failed(byHand && none.contains(document.activeElement)); });
        };
        window.clearTimeout(wait);
        menuAsked += 1;
        if (byHand) { ask(); return; }
        if (!find && titlesOf && titlesOf.question === query()) show(titlesOf.options);
        else if (known.length) {
          var held = known.filter(function (o) { return o.label.toLowerCase().indexOf(low) >= 0; });
          show(held);
          if (!held.length) scroll.appendChild(el('div', 'hx-opt-skel is-late', el('i', 'skel')));
        }
        else {
          show([]);
          for (var i = 0; i < 8; i++) scroll.appendChild(el('div', 'hx-opt-skel', el('i', 'skel')));
        }
        if (find) wait = window.setTimeout(ask, TYPING_MS);
        else ask();
      }

      var clear = q('.hx-x', menu);
      clear.addEventListener('click', function () {
        field.value = '';
        field.focus({ preventScroll: true });
        typedIn();
      });
      none.addEventListener('click', function (e) {
        var again = e.target.closest('[data-titles-retry]');
        if (!again) return;
        /* Safari focuses no button that is clicked. */
        again.focus({ preventScroll: true });
        look(true);
      });
      function typedIn() {
        field.parentNode.classList.toggle('has-q', !!field.value);
        look();
      }
      field.addEventListener('input', typedIn);
      look();
    }

    function dateForm(scroll) {
      var ends = F.date && !DATES[F.date] ? F.date.split('..') : ['', ''];
      var form = el('form', 'hx-dates');
      var fields = ['From', 'To'].map(function (label, i) {
        var f = document.createElement('input');
        f.className = 'inp';
        f.setAttribute('type', 'date');
        f.setAttribute('max', dayText(new Date()));
        f.value = ends[i] || '';
        form.appendChild(el('label', '', [label, f]));
        return f;
      });
      var wrong = el('span', 'hx-dates__e', 'The first day is after the last.');
      wrong.setAttribute('role', 'alert');
      wrong.hidden = true;
      form.appendChild(wrong);
      var show = el('button', 'btn btn--primary', 'Show these days');
      form.appendChild(show);
      /* Nothing to show until a day is set. */
      function ready() { show.disabled = !(fields[0].value || fields[1].value); }
      fields.forEach(function (f) { f.addEventListener('input', ready); f.addEventListener('change', ready); });
      ready();
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        var a = fields[0].value;
        var b = fields[1].value;
        if (!a && !b) return;
        wrong.hidden = !(a && b && a > b);
        if (!wrong.hidden) { fields[0].focus({ preventScroll: true }); return; }
        choose('date', a + '..' + b);
      });
      menu.appendChild(form);
      Object.keys(DATES).forEach(function (d) { scroll.appendChild(option('date', d, el('span', 'n', DATES[d]))); });
    }

    function openMenu(k, btn) {
      if (menuOf === k) { closeMenu(true); return; }
      closeMenu(false);
      menuOf = k;
      menuAsked += 1;
      empty(menu);
      menu.setAttribute('aria-label', NAMES[k]);
      menu.classList.toggle('hx-menu--titles', k === 'title');
      menu.appendChild(el('div', 'hx-menu__h', [el('span', '', NAMES[k]), button('', icon('i-xmark'), { 'aria-label': 'Close', 'data-menu-close': '' })]));
      var find = null;
      if (k === 'title') {
        find = document.createElement('input');
        find.setAttribute('type', 'search');
        find.setAttribute('placeholder', 'Find a title');
        find.setAttribute('aria-label', 'Find a title');
        find.setAttribute('maxlength', '200');
        menu.appendChild(el('div', 'hx-menu__f', [find, button('hx-x', icon('i-xmark'), { 'aria-label': 'Clear' })]));
      }
      var scroll = el('div', 'hx-menu__scroll');
      scroll.setAttribute('role', 'menu');
      scroll.setAttribute('aria-label', NAMES[k]);
      menu.appendChild(scroll);
      if (k === 'user') userOptions().forEach(function (o) { scroll.appendChild(o); });
      if (k === 'action') actionOptions().forEach(function (o) { scroll.appendChild(o); });
      if (k === 'date') dateForm(scroll);
      if (k === 'user' || k === 'action') fillCounts(k, scroll);
      if (find) {
        titleMenu(scroll, find);
      }
      var r = btn.getBoundingClientRect();
      var left = Math.max(12, Math.min(r.left, document.documentElement.clientWidth - 312));
      /* The veil covers what the menu is placed in, which a pane drawn as glass makes its own. */
      var origin = veil.getBoundingClientRect();
      menu.style.left = left - origin.left + 'px';
      menu.style.top = r.bottom + 6 - origin.top + 'px';
      menu.style.maxHeight = phone() ? '' : Math.min(440, window.innerHeight - r.bottom - 20) + 'px';
      if (menu.style.setProperty) menu.style.setProperty('--ox', r.left - left + 30 + 'px');
      btn.setAttribute('aria-expanded', 'true');
      menu.classList.add('on');
      veil.classList.add('on');
      var checked = MM.dom.findByAttr(menu, 'aria-checked', 'true');
      /* On a phone a field would bring up the keyboard over the sheet. */
      var first = phone() ? menu : find || checked || q('.hx-opt', menu);
      (first || menu).focus({ preventScroll: true });
    }

    function closeMenu(back) {
      if (!menuOf) return;
      var k = menuOf;
      menuOf = null;
      menu.classList.remove('on');
      veil.classList.remove('on');
      var b = MM.dom.findByAttr(chipsBox, 'data-menu', k);
      if (b) b.setAttribute('aria-expanded', 'false');
      if (back) focusChip(k);
    }

    function menuKeys(e) {
      if (e.key === 'Escape') { e.preventDefault(); closeMenu(true); return; }
      if (e.key === 'Tab') {
        var stops = MM.dom.qa('button, input', menu).filter(function (n) {
          return n.getClientRects().length && window.getComputedStyle(n).visibility !== 'hidden';
        });
        /* Safari's own step passes over buttons, and out of the menu. */
        e.preventDefault();
        var at = stops.indexOf(document.activeElement);
        if (e.shiftKey) at = at <= 0 ? stops.length - 1 : at - 1;
        else at = (at + 1) % stops.length;
        stops[at].focus({ preventScroll: true });
        return;
      }
      var edge = e.key === 'Home' || e.key === 'End';
      var inField = e.target.tagName === 'INPUT';
      if (!edge && e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
      if (inField && (edge || e.target.getAttribute('type') === 'date')) return;
      var opts = MM.dom.qa('.hx-opt', menu).filter(function (o) { return !o.hidden; });
      if (!opts.length) return;
      e.preventDefault();
      if (edge) { opts[e.key === 'Home' ? 0 : opts.length - 1].focus(); return; }
      var down = e.key === 'ArrowDown';
      var i = opts.indexOf(document.activeElement);
      opts[i < 0 ? (down ? 0 : opts.length - 1) : (i + (down ? 1 : -1) + opts.length) % opts.length].focus();
    }

    /* --- opening and folding a row --- */

    function syncEvent(row) {
      var id = row.getAttribute('data-event');
      /* Only what is recorded has a number to link to; a sitting has not. */
      if (!/^\d+$/.test(id)) return;
      if (row.open) opened = id;
      else if (opened === id) opened = null;
      else return;
      go('replace');
    }

    /* Slide what follows the row, up to the page's end, along with its details. */
    function slideBelow(row, body, closing) {
      if (!body.animate || reduceMotion()) return [];
      var style = window.getComputedStyle(body);
      var timing = { duration: parseFloat(style.animationDuration) * 1000, easing: style.animationTimingFunction };
      var height = body.offsetHeight;
      var away = 'translateY(' + -height + 'px)';
      var below = [];
      for (var from = row; from && from !== root; from = from.parentNode) {
        for (var n = from.nextElementSibling; n; n = n.nextElementSibling) below.push(n);
      }
      var moves = below.map(function (node) {
        return node.animate({ transform: closing ? ['none', away] : [away, 'none'] },
          Object.assign({ fill: closing ? 'forwards' : 'none', composite: 'add' }, timing));
      });
      var card = row.closest('.hx-card');
      if (card && card.animate) {
        var whole = 'inset(0 0 0 0 round 12px)';
        var cut = 'inset(0 0 ' + height + 'px 0 round 12px)';
        moves.push(card.animate({ clipPath: closing ? [whole, cut] : [cut, whole] },
          Object.assign({ fill: closing ? 'forwards' : 'none' }, timing)));
      }
      return moves;
    }

    function fold(row) {
      var body = row.querySelector('.hist-body');
      var done = false;
      var slides = [];
      function finish() {
        if (done) return;
        done = true;
        row.classList.remove('is-closing');
        row.removeAttribute('open');
        slides.forEach(function (a) { a.cancel(); });
        syncEvent(row);
        near();
      }
      if (reduceMotion()) return finish();
      row.classList.add('is-closing');
      slides = slideBelow(row, body, true);
      body.addEventListener('animationend', finish, { once: true });
      window.setTimeout(finish, CLOSE_FALLBACK_MS);
    }

    function onCopy(btn) {
      var text = Array.prototype.map.call(btn.closest('.hist').querySelectorAll('.hist-field'), function (f) {
        var dd = f.querySelector('dd');
        var utc = dd.getAttribute('title');
        return f.querySelector('dt').textContent + ': ' + dd.textContent + (utc ? ' (' + utc + ')' : '');
      }).join('\n');
      copyText(text).then(function () {
        btn.focus();
        if (window.UIFeedback) window.UIFeedback.toast('Details copied.', { variant: 'success' });
      }, function () {
        btn.focus();
        if (window.UIFeedback) window.UIFeedback.error('Couldn’t copy. Select the text and copy it by hand.');
      });
    }

    function onSummary(e, row) {
      if (row.open && !row.classList.contains('is-closing')) {
        e.preventDefault();
        fold(row);
      } else if (row.classList.contains('is-closing')) {
        e.preventDefault();
      } else {
        /* Open by the next frame, and not yet painted. */
        window.requestAnimationFrame(function () {
          if (row.open) slideBelow(row, row.querySelector('.hist-body'), false);
        });
      }
    }

    /* --- wiring --- */

    root.addEventListener('click', function (e) {
      /* Within the list alone: the pane's view holds a data-title of its own. */
      function hit(sel) {
        var n = e.target.closest(sel);
        return n && root.contains(n) ? n : null;
      }
      var b;
      if ((b = hit('.hist-sum'))) onSummary(e, b.parentNode);
      else if ((b = hit('[data-hist-copy]'))) onCopy(b);
      else if ((b = hit('[data-menu]'))) openMenu(b.getAttribute('data-menu'), b);
      else if ((b = hit('[data-clear]'))) {
        var k = b.getAttribute('data-clear');
        choose(k, '');
      } else if ((b = hit('[data-title]'))) choose('title', b.getAttribute('data-title'));
      else if ((b = hit('[data-user]'))) choose('user', b.getAttribute('data-user'));
      else if ((b = hit('[data-group]'))) {
        typing = false;
        F.action = b.getAttribute('data-group');
        closeMenu(false);
        change(false);
        focusChip('action');
      } else if (hit('[data-hist-newest]')) change(false);
      else if (hit('[data-hist-clear]')) clearAll();
      else if (hit('[data-hist-retry]')) retry();
      else if (hit('[data-hist-more]')) {
        var failing = q('.hx-fail', more);
        if (failing) {
          foot();
          q('[data-hist-more]', more).focus({ preventScroll: true });
        }
        loadMore(true);
      } else if (hit('.hx-x')) {
        input.value = '';
        searchNow();
        search.classList.remove('has-q');
        input.focus({ preventScroll: true });
      }
    });

    menu.addEventListener('click', function (e) {
      var b = e.target.closest('.hx-opt');
      if (b) {
        var k = b.getAttribute('data-k');
        var v = b.getAttribute('data-v');
        choose(k, F[k] === v ? '' : v);
      } else if (e.target.closest('[data-menu-close]')) closeMenu(true);
    });
    menu.addEventListener('keydown', menuKeys);
    veil.addEventListener('click', function () { closeMenu(true); });

    list.addEventListener('toggle', function (e) {
      if (e.target.open) syncEvent(e.target);
    }, true);

    q('form.hx-line', root).addEventListener('submit', function (e) {
      e.preventDefault();
      searchNow();
    });
    input.addEventListener('input', function () {
      search.classList.toggle('has-q', !!input.value);
      window.clearTimeout(typed);
      typed = window.setTimeout(searchNow, TYPING_MS);
    });
    input.addEventListener('blur', function () { typing = false; });
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || !input.value) return;
      e.preventDefault();
      input.value = '';
      search.classList.remove('has-q');
      searchNow();
    });

    document.addEventListener('keydown', function (e) {
      if (!shown() || e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || menuOf || tools.hidden) return;
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || document.querySelector('.profile-menu[open]')) return;
      e.preventDefault();
      input.focus({ preventScroll: true });
    });

    window.addEventListener('resize', function () {
      if (!shown()) return;
      if (phone()) menu.style.maxHeight = '';
      else closeMenu(false);
      near();
    });

    /* Back and Forward move the shell's address; the list follows it while it is shown. */
    function follow() {
      if (here() === at) return;
      at = here();
      window.clearTimeout(typed);
      typing = false;
      closeMenu(false);
      readAddress();
      input.value = F.q;
      chips();
      load(false);
    }
    window.addEventListener('popstate', function () { if (shown()) follow(); });
    document.addEventListener('mm:you-shown', function (e) {
      if (!e.detail || e.detail.group !== 'history') return;
      bindScroll();
      follow();
      near();
      freshen();
      if (counted()) showPicked(false);
    });
    document.addEventListener('mm:you-hidden', function (e) {
      if (!e.detail || e.detail.group !== 'history') return;
      window.clearTimeout(typed);
      input.value = F.q;
      search.classList.toggle('has-q', !!F.q);
      closeMenu(false);
    });

    at = here();
    var unread = readAddress();
    /* The pane is fetched once, so what it was sent may be for another address than this. */
    var same = ['q', 'user', 'action', 'title'].every(function (k) { return F[k] === (data.filters[k] || ''); }) &&
      (opened ? data.items.some(function (i) { return String(i.id) === opened; }) : String(data.page || 1) === (pageAt || '1'));
    input.value = F.q;
    chips();
    bindScroll();
    if (unread) go('replace');
    if (F.date || unread || !same) load(true);
    else {
      show({ items: data.items, cursor: data.cursor, total: data.total, page: data.page });
      tellEverything();
    }
  }

  /* Once for each History pane, however often the script runs. */
  function init() {
    var root = document.querySelector('[data-hist]:not([data-mounted])');
    var group = root && (root.closest('[data-you-group]') || document);
    var island = group && group.querySelector('#history-data');
    if (!root || !island) return;
    root.setAttribute('data-mounted', '');
    start(root, JSON.parse(island.textContent), group);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
