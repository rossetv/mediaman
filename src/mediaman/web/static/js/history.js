/**
 * The panel's Activity — everyone's events and plays for an admin, else a person's own, and what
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
 *    others than before. After mediaman has not answered for a while they are read again at once,
 *    and what is open stays open.
 *  - Only the last question's answer is shown: a slower one before it is dropped.
 *  - Events of one day that tell of the same thing share a row, which opens to a line for each of
 *    them; every event is in one row, in whatever order the pages bring them.
 *  - A row opens in place. Opening one keeps `event=<id>` in the address (a replace, so Back does
 *    not step through every row), so it is still open after Back.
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
  var NAMES = { action: 'Type', user: 'Person', title: 'Title', date: 'Day' };

  var DISK = '_disk:';
  /* Events of a disk or of the upgrade, not of a title: the line's object is not one to filter by. */
  var NOT_A_TITLE = ['eviction_stopped', 'eviction_limit', 'eviction_allowed', 'eviction_resumed', 'room_asked', 'deletions_called_off'];

  /* What an action is said as, its kind and its icon. */
  var ACTIONS = {
    scheduled_deletion: ['scheduled the deletion of', 'del', 'i-clock'],
    snoozed: ['kept', 'keep', 'i-lock'],
    kept: ['kept', 'keep', 'i-lock'],
    kept_show: ['kept the show', 'keep', 'i-lock'],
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
    'login.success': 'signed in',
    'login.second_step': 'entered their password',
    'logout': 'signed out',
    'user.created': 'added {name} as {role}',
    'user.deleted': 'deleted the user {name}',
    'user.role_changed': 'made {name} {role}',
    'user.asking': 'switched asking for titles {onoff} for {name}',
    'user.email_updated': 'changed {name}’s email address',
    'user.email_change_asked': 'asked to change their email address',
    'user.email_change_cancelled': 'cancelled a change of email address',
    'user.unlocked': 'unlocked {name}',
    'user.signed_out': 'signed {name} out',
    'user.password_reset': 'reset {name}’s password',
    'user.sign_in_reset': 'reset {name}’s sign-in',
    'user.delete.rate_limited': 'was held back from deleting users',
    'user.email_update.rate_limited': 'was held back from changing email addresses',
    'password.changed': 'changed a password',
    'password.force_changed': 'changed a password',
    'password.change_failed': 'failed to change a password',
    'password.force_change_failed': 'failed to change a password',
    'password.weak_detected': 'has a weak password',
    'reauth.granted': 'confirmed it was them',
    'reauth.failed': 'failed to confirm it was them',
    'reauth.passkey': 'confirmed with a passkey',
    'login.code_failed': 'entered a wrong sign-in code',
    'passkey.added': 'added a passkey',
    'passkey.removed': 'removed a passkey',
    'two_step.on': 'turned on two-step sign-in',
    'two_step.off': 'turned off two-step sign-in',
    'codes.made': 'made new recovery codes',
    'mcp.window_opened': 'opened ten minutes to connect a Claude',
    'mcp.connected': 'connected a Claude',
    'mcp.refused': 'had a Claude refused',
    'mcp.play': 'played {title} on a TV via Claude',
    'session.destroy': 'ended a session',
    'session.revoke_one': 'signed out a device',
    'session.revoke_all': 'ended all sessions',
    'settings.write': 'changed settings',
    'settings.write.throttled': 'was held back from changing settings',
    'scan.triggered': 'started a scan',
    'scan.cleared': 'cleared the leaving list',
    'library.sync': 'synced the library',
    'library.sync.failed': 'couldn’t sync the library',
    'newsletter.started': 'started sending the weekly email',
    'newsletter.sent': 'sent the weekly email',
    'subscriber.added': 'added a subscriber',
    'subscriber.removed': 'removed a subscriber',
    'subscriber.opted_out': 'turned an email off',
    'subscriber.opted_in': 'turned an email back on',
    'plex.linked': 'linked Plex',
    'plex.unlinked': 'unlinked Plex',
    'plex.link_started': 'began to link Plex',
    'plex.link_failed': 'couldn’t link Plex',
    'tv.paired': 'paired {device}',
    'tv.joined': 'added {device} to their TVs',
    'tv.taken_over': 'took over {device}',
    'tv.unpaired': 'took {device} off {whose} TVs',
    'tv.left': 'took {device} off {whose} TVs',
    'tv.pairing_locked': 'had TV pairing paused after many wrong codes',
    'tv.play_replaced': 'played over a title on a TV',
    'tv.together': 'began watching a title together on {device}',
    'tv.together_ended': 'stopped watching a title together on {device}',
    'tv.app.play': 'played {title}',
    'tv.app.request': 'asked for {title}',
    'tv.app.viewer': 'was picked as who is watching',
    'aes.canary_failed': 'found the encryption check failing',
    'aes.key_rotated': 'changed the encryption key',
    'auto_abandon.fired': 'gave up on a download'
  };
  /* The page each stored setting is on, by its name. */
  var SETTING_PAGES = [
    [/^plex_libraries$|^disk_thresholds$|^library_sync_interval$/, 'settings/libraries', 'Libraries'],
    [/^(plex_url|plex_token|tmdb_read_token|omdb_api_key|base_url)$/, 'settings/connections', 'Connections'],
    [/^(mail|ses_|smtp_)|^scan_(day|time|timezone)$/, 'settings/email', 'Email'],
    [/^(ai_|openai_|anthropic_|suggestions_)/, 'settings/ai', 'AI'],
    [/^(eviction_mode|keep_free_gb|daily_limit_gb|daily_limit_on|evict_only_recoverable)$/, 'storage', 'Disk space'],
    [/^keep_signed_in$/, 'settings/users', 'People'],
    [/^google_cast_enabled$/, 'tvs', 'TVs']
  ];

  /* A line of an event's details, by its label, or ''. */
  function detailOf(item, label) {
    var found = (item.fields || []).filter(function (f) { return f.key === 'detail' && f.label === label; })[0];
    return found && !found.empty ? found.value : '';
  }

  /* The words for what a person did: {verb, object, after}, the object being whom or what it was
     done to. */
  function didOf(item, event) {
    var user = detailOf(item, 'New user') || detailOf(item, 'User');
    var role = detailOf(item, 'Role').toLowerCase();
    var words = {
      name: user || 'someone',
      title: detailOf(item, 'Title'),
      device: detailOf(item, 'Device') || 'a TV',
      role: role ? (/^[aeiou]/.test(role) ? 'an ' : 'a ') + role : 'a user',
      onoff: detailOf(item, 'Allowed') === 'No' ? 'off' : 'on',
      whose: user && user !== item.actor ? user + '’s' : 'their'
    };
    var said = DEEDS[event];
    var object = /\{(name|device|title)\}/.exec(said);
    function fill(text) { return text.replace(/\{(\w+)\}/g, function (all, key) { return words[key]; }).trim(); }
    if (!object) return { verb: fill(said), object: '' };
    // The parts of a line are set apart by spaces, so a possessive goes with its name.
    var tail = said.slice(object.index + object[0].length);
    var owns = tail.indexOf('’s') === 0 ? '’s' : '';
    return {
      verb: fill(said.slice(0, object.index)), object: words[object[1]] + owns,
      after: fill(tail.slice(owns.length))
    };
  }

  /* The page of the settings an event names, where they are all on one. */
  function settingsPage(item) {
    var found = detailOf(item, 'Settings').split(', ').map(function (words) {
      var key = words.toLowerCase().replace(/ /g, '_');
      return SETTING_PAGES.filter(function (p) { return p[0].test(key); })[0];
    });
    var one = found[0];
    return one && found.every(function (p) { return p === one; }) ? one.slice(1) : null;
  }
  /* Events of a library and of a download, for the page they lead to. */
  var LIBRARY_EVENTS = ['library_left_out', 'library_disk_unread'];
  var DOWNLOAD_EVENTS = /^(downloaded|re_downloaded|download_cancelled|copy_chosen|copy_given_up|chosen_\w+)$/;
  /* The colour of the small mark on a face, by the event's kind. */
  var MARK_COLOURS = { play: 'play', evict: 'del', del: 'del', bad: 'warn' };

  var el = window.MM.dom.el;

  function button(className, kids, attrs) {
    var b = el('button', className, kids);
    b.setAttribute('type', 'button');
    Object.keys(attrs || {}).forEach(function (k) { b.setAttribute(k, attrs[k]); });
    return b;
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
    var search = q('.ac-search', root);
    var input = q('.ac-find', root);
    var clearFind = q('.ac-x', root);
    var chipsBox = q('.hx-chips', root);
    var sum = q('.ac-sum', root);
    var count = q('.ac-sum span', root);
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
    var known = {};        // and every id ever listed, to tell which are new
    var lastRow = null;    // the last event listed
    var opened = null;     // the id of the event the address opens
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
    var pageAt = '';       // the page of the list the address names, past the first
    var at = '';           // the address listed
    var scrollEl = null;

    function shown() { return !!(MM.you && MM.you.shown('activity')); }
    function scroller() { return MM.you && MM.you.scroller('history'); }

    /* The pane's own keys of the address, as a URLSearchParams. */
    function params() {
      var place = MM.history && MM.history.address;
      return new URLSearchParams(place ? place.read() : '');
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

    function picture(url, alt) {
      var img = document.createElement('img');
      img.setAttribute('src', url);
      img.setAttribute('alt', alt || '');
      img.setAttribute('loading', 'lazy');
      img.setAttribute('decoding', 'async');
      img.setAttribute('data-broken-on-error', '');
      return img;
    }

    /* A photo is asked for at 3 times the size it is drawn at (phones are 3x), rounded up to one the server keeps. */
    function face(name, url, unsigned, size) {
      var span;
      if (url) {
        span = el('span', 'gl-face', picture(url.indexOf('/api/avatars/') === 0 ? url + '&s=' + size : url));
      } else if (!name || unsigned) {
        span = el('span', 'gl-ico is-mm', icon(unsigned ? 'i-user' : 'i-gear'));
      } else {
        span = el('span', 'gl-ico is-gone', name.charAt(0).toUpperCase());
      }
      span.setAttribute('aria-hidden', 'true');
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
      if (/^sec:(user\.(unlocked|sign_in_reset)|settings\.write)$/.test(item.action) && item.actor) return { name: 'the command line', unsigned: true };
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
        var facts = item.media_type === 'movie' ? ['Film', item.year] : [];
        if (item.summary) facts.push(item.summary);
        if (item.finished && !several) facts.push(item.runtime_text);
        out.sub = facts.filter(Boolean).join('\u00a0\u00b7\u00a0');
        out.kind = 'play';
        out.icon = item.finished ? 'i-check' : 'i-play';
      } else if (item.is_security) {
        var event = item.action.slice(4);
        var deed = DEEDS[event];
        out.kind = /^(login|logout|session|password|reauth|passkey|two_step|codes|mcp\.(window|connected|refused))/.test(event) ? 'sign' : 'people';
        out.icon = out.kind === 'sign' ? 'i-key' : /^(user|subscriber)/.test(event) ? 'i-users'
          : /^newsletter/.test(event) ? 'i-envelope' : /^(scan|library)/.test(event) ? 'i-rotate-right'
            : /^plex/.test(event) ? 'i-plug' : 'i-gear';
        if (/failed|throttled|rate_limited/.test(event)) { out.kind = 'bad'; out.icon = 'i-triangle-exclamation'; }
        out.verb = '';
        out.object = '';
        if (event === 'newsletter.sent') {
          var sent = /^(\d+) sent$/.exec(out.sub);
          if (sent) out.sub = 'To ' + sent[1] + (sent[1] === '1' ? ' person' : ' people');
        }
        // Words about a title say nothing without one.
        if (!deed || (/\{title\}/.test(deed) && !detailOf(item, 'Title'))) out.label = item.line_title;
        else {
          var did = didOf(item, event);
          out.verb = did.verb;
          out.object = did.object;
          out.after = did.after;
          // The words name whom it was done to, so the line under them need not.
          if (/\{name\}/.test(deed)) out.sub = '';
          // Nor the title, only where it was.
          var device = detailOf(item, 'Device');
          if (/\{title\}/.test(deed)) out.sub = device ? (event === 'mcp.play' ? 'On ' : 'From ') + device : '';
        }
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
        put(triedName(item) ? marked('b', triedName(item)) : marked('span', 'an unknown name'));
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

    /* The poster of the title a row is of; its tinted stand-in where none is known or it fails. */
    function posterOf(items) {
      var titled = items.filter(hasTitle);
      var item = titled.filter(function (i) { return i.poster; })[0] || titled[0];
      if (!item) return null;
      var box = el('span', 'gl-poster', item.poster ? picture(item.poster) : null);
      var title = item.line_title.split(/\s\u00b7\s(?:Season |Specials)/)[0];
      window.MMWatch.core.standIn(box, { title: title, media_type: item.media_type }, item.poster);
      box.setAttribute('aria-hidden', 'true');
      return box;
    }

    /* The page of the panel an event is about, as [place, its name]; none where there is none, or
       where this person has no such page. */
    function pageOf(item) {
      var page = null;
      if (item.is_security) {
        var event = item.action.slice(4);
        var mine = item.actor === data.me;
        if (/^tv\./.test(event)) page = ['tvs', 'TVs'];
        else if (event === 'settings.write') page = settingsPage(item);
        else if (/^plex\./.test(event)) page = ['settings/connections/plex', 'Plex'];
        else if (/^(newsletter|subscriber)\./.test(event)) page = ['settings/email', 'Email'];
        else if (/^user\./.test(event)) page = [item.person ? 'settings/users/' + item.person : 'settings/users', 'People'];
        else if (/^(library|scan)\./.test(event)) page = ['settings/libraries', 'Libraries'];
        else if (mine && /^(passkey|two_step|codes|password)\./.test(event)) page = ['profile/security', 'Security'];
        else if (mine && /^mcp\.(window|connected|refused)/.test(event)) page = ['profile/claude', 'Connect Claude'];
      } else if (item.action === 'play') {
        return null;
      } else if (item.action === 'evicted' || item.action === 'evicted_trial') {
        page = ['storage/evicted', 'Evicted titles'];
      } else if (LIBRARY_EVENTS.indexOf(item.action) >= 0) {
        page = ['settings/libraries', 'Libraries'];
      } else if ('before' in item || DOWNLOAD_EVENTS.test(item.action)) {
        page = ['downloads', 'Downloads'];
      } else if (ACTIONS[item.action]) {
        page = ['storage', 'Disk space'];
      }
      if (!page || (!data.admin && !/^(downloads|tvs|profile\/)/.test(page[0]))) return null;
      return page;
    }

    function actions(items) {
      var box = el('div', 'ac-acts');
      var top = items[0];
      var titles = [];
      var whos = [];
      items.forEach(function (i) {
        if (hasTitle(i) && titles.indexOf(i.line_title) < 0) titles.push(i.line_title);
        var name = whoOf(i).name;
        if (data.admin && i.who.kind !== 'system' && name && !whos.some(function (w) { return w.value === i.who.value; })) {
          whos.push({ value: i.who.value, name: name });
        }
      });
      if (titles.length === 1) {
        box.appendChild(button('gl-btn', titles[0].length > 28 ? 'Only this title' : 'Only ' + titles[0], { 'data-title': titles[0] }));
      }
      whos.forEach(function (w) {
        box.appendChild(button('gl-btn', 'Only ' + (w.name.length > 22 ? 'this user' : w.name), { 'data-user': w.value }));
      });
      box.appendChild(button('gl-btn', 'Copy details', { 'data-hist-copy': '' }));
      var page = pageOf(top);
      if (page) box.appendChild(button('gl-link', page[1], { 'data-you-go': page[0] }));
      return box;
    }

    function fieldsOf(item) {
      var fields = el('dl', 'ac-fields');
      item.fields.forEach(function (f) {
        if (f.empty) return;
        var moment = f.at ? new Date(f.at) : NaN;
        var dd = el('dd', '', f.key === 'record' ? el('code', 'hx-rec', f.value) : isNaN(moment) ? f.value : fullTime(moment));
        if (!isNaN(moment)) dd.setAttribute('title', f.value);
        if (item.progress && f.key === 'progress') {
          var done = el('i');
          done.style.width = Math.round(item.progress.fraction * 100) + '%';
          dd.appendChild(el('span', 'gl-bar', done));
        }
        fields.appendChild(el('div', 'hist-field', [el('dt', '', f.label), dd]));
      });
      return fields;
    }

    /* A row that opens in place: its summary, and the fold that holds *inside*. */
    function opening(className, inside) {
      var summary = button('gl-row hist-sum', [], { 'aria-expanded': 'false' });
      var fold = el('div', 'gl-fold', el('div', '', el('div', 'ac-in', inside)));
      fold.inert = true;
      return el('div', 'ac-e ' + className, [summary, fold]);
    }

    function setOpen(row, on) {
      if (on) row.setAttribute('open', '');
      else row.removeAttribute('open');
      var summary = row.firstElementChild;
      summary.setAttribute('aria-expanded', String(on));
      var fold = summary.nextElementSibling;
      fold.classList.toggle('is-open', on);
      fold.inert = !on;
    }

    function isOpen(row) { return row.hasAttribute('open'); }

    function faces(people, mark) {
      var box = el('span', 'ac-who' + (people.length > 1 ? ' ac-who--two' : ''), people);
      box.appendChild(mark);
      return box;
    }

    function markOf(what) {
      var mark = el('i', 'ac-mark hx-act hx-act--' + what.kind + ' ac-mark--' + (MARK_COLOURS[what.kind] || 'plain'), icon(what.icon));
      mark.setAttribute('aria-hidden', 'true');
      return mark;
    }

    function summaryOf(who, msg, items, time) {
      return [who, msg, posterOf(items), time, icon('i-chevron-down', 'ac-chev')].filter(Boolean);
    }

    function timeOf(item) {
      var at = momentOf(item);
      var time = el(at ? 'time' : 'span', 'ac-time', at ? clock(at) : String(item.created_at).slice(0, 16));
      if (at) {
        time.setAttribute('datetime', at.toISOString());
        var field = timeField(item);
        time.setAttribute('title', fullTime(at) + ' (' + field.value + ')');
      }
      return time;
    }

    function rowOf(item) {
      var what = deedOf(item);
      var who = whoOf(item);
      var row = opening('hist', [fieldsOf(item), actions([item])]);
      row.setAttribute('data-event', item.id);
      var msg = el('span', 'gl-row__t', lineOf(item, what));
      if (what.sub) {
        var sub = marked('small', what.sub);
        sub.className = 'hx-l2';
        msg.appendChild(sub);
      }
      var mine = face(item.who.kind === 'system' ? '' : who.name || '?', item.avatar, who.unsigned, 224);
      row.firstElementChild.append.apply(row.firstElementChild, summaryOf(faces([mine], markOf(what)), msg, [item], timeOf(item)));
      return row;
    }

    /* --- events told on one row --- */

    /* --- events told on one row --- */

    var PLAYED_TOGETHER_MS = 15 * 6e4;
    var SIGNING = /^sec:(login\.(success|second_step)|logout)$/;
    var CONFIRMING = /^sec:reauth\.(granted|passkey)$/;
    var SIGN_FAILED = /^sec:(login\.(failed|code_failed)|reauth\.failed)$/;
    var STORY = /^(downloaded|re_downloaded|download_cancelled|cancelled_yours|copy_chosen|came_in|replaced|not_got|chosen_\w+)$/;
    /* Deeds that share a row, by what the row calls them. */
    var SAME_DEED = {
      deleted: 'deleted', evicted: 'evicted', scheduled_deletion: 'scheduled', snoozed: 'kept', kept: 'kept', kept_show: 'kept',
      unprotected: 'unkept', removed_show_keep: 'unkept'
    };

    /* What an eviction was for, without the sizes its line ends in. */
    function whyOf(item) { return item.summary.replace(/(^|\s\u00b7\s)[\d.]+\s[KMGTP]?B (freed|would be freed).*$/, ''); }

    /* The name a failed sign-in was for, or '' for one that is no account. A viewer's are their own. */
    function triedName(item) {
      if (!data.admin) return item.actor || data.me;
      return people[item.actor] && people[item.actor].kind === 'account' ? item.actor : '';
    }

    /* What events of one day must share to stand on one row; '' for one that always stands alone. */
    function lotKey(item) {
      var a = item.action;
      /* A row says when its events were, so one with no readable time stands alone. */
      if (!momentOf(item)) return '';
      if (a === 'play') {
        var parts = (item.episodes || []).map(function (e) {
          /* Only one record of an episode may carry its name, so the numbers tell it where they are known. */
          var numbered = e.season != null && e.episode != null;
          return [e.season, e.episode, numbered ? '' : e.title].join(':');
        });
        return item.plex_rating_key ? ['play', item.media_type, item.plex_rating_key, parts.join()].join('|') : '';
      }
      if (SIGNING.test(a)) return 'sign|' + item.who.value;
      if (CONFIRMING.test(a)) return 'confirm|' + item.who.value;
      if (SIGN_FAILED.test(a)) return a + '|' + triedName(item);
      if (STORY.test(a)) {
        var title = item.line_title.split(/\s\u00b7\s(?:Season |Specials)/)[0];
        return title && title !== 'Unknown' ? 'story|' + title : '';
      }
      var deed = Object.prototype.hasOwnProperty.call(SAME_DEED, a) && SAME_DEED[a];
      return deed ? [deed, item.who.value, deed === 'evicted' ? item.detail || whyOf(item) : ''].join('|') : '';
    }

    function joins(lot, item) {
      if (item.action !== 'play') return true;
      return lot.every(function (r) { return r.item.who.value !== item.who.value; }) &&
        lot.some(function (r) { return Math.abs(r.at - momentOf(item)) <= PLAYED_TOGETHER_MS; });
    }

    /* Events of one title, apart where their numbers say they are two titles of that name. */
    function byNumber(recs) {
      var lots = [];
      var bare = [];
      function count(r) { return (r.item.tmdb_id ? 2 : 0) + (r.item.tvdb_id ? 1 : 0); }
      recs.slice().sort(function (a, b) { return count(b) - count(a) || a.pos - b.pos; }).forEach(function (r) {
        if (!count(r)) { bare.push(r); return; }
        var fits = lots.filter(function (l) {
          return ['tmdb_id', 'tvdb_id'].every(function (k) { return !l[k] || !r.item[k] || l[k] === r.item[k]; });
        });
        var same = fits.filter(function (l) { return ['tmdb_id', 'tvdb_id'].some(function (k) { return l[k] && l[k] === r.item[k]; }); });
        var lot = same[0] || (fits.length === 1 ? fits[0] : null);
        if (!lot) { lot = { recs: [] }; lots.push(lot); }
        lot.recs.push(r);
        lot.tmdb_id = lot.tmdb_id || r.item.tmdb_id;
        lot.tvdb_id = lot.tvdb_id || r.item.tvdb_id;
      });
      var out = lots.map(function (l) { return l.recs; });
      if (out.length > 1) return out.concat(bare.map(function (r) { return [r]; }));
      return [(out[0] || []).concat(bare)];
    }

    /* A film and a show of one name are two titles. An event of neither kind goes with the only one
       there is, and stands alone where there are two. */
    function byKind(recs) {
      var kinds = ['movie', 'tv'].filter(function (k) { return recs.some(function (r) { return r.item.media_type === k; }); });
      if (kinds.length < 2) return byNumber(recs);
      var out = [];
      kinds.forEach(function (k) { out = out.concat(byNumber(recs.filter(function (r) { return r.item.media_type === k; }))); });
      return out.concat(recs.filter(function (r) { return kinds.indexOf(r.item.media_type) < 0; }).map(function (r) { return [r]; }));
    }

    /* A day's events, the newest first, as the rows that tell them: each event in one. */
    function lotsOf(recs) {
      var lots = [];
      var keyed = Object.create(null);
      var stories = Object.create(null);
      recs.forEach(function (r) {
        var key = lotKey(r.item);
        if (!key) { lots.push([r]); return; }
        if (key.indexOf('story|') === 0) { (stories[key] = stories[key] || []).push(r); return; }
        var held = keyed[key] = keyed[key] || [];
        var lot = held.filter(function (l) { return joins(l, r.item); })[0];
        if (!lot) { lot = []; held.push(lot); lots.push(lot); }
        lot.push(r);
      });
      Object.keys(stories).forEach(function (key) { lots = lots.concat(byKind(stories[key])); });
      lots.forEach(function (l) { l.sort(function (a, b) { return a.pos - b.pos; }); });
      return lots.sort(function (a, b) { return a[0].pos - b[0].pos; });
    }

    function times(n) { return n === 1 ? 'once' : n === 2 ? 'twice' : n + ' times'; }
    function listOf(names) { return names.length < 2 ? names[0] : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1]; }
    function dotted(parts) { return parts.filter(Boolean).join('\u00a0\u00b7 '); }

    /* A size in the server's words, of the exact bytes. */
    function sizeText(bytes) {
      var units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
      function said(i) {
        var v = bytes / Math.pow(1024, i);
        /* Python rounds an exact half to the even digit, where toFixed goes up. */
        var down = v < 100 ? (v * 4) % 4 === 1 : v % 2 === 0.5;
        return (down ? v - 0.01 : v).toFixed(v < 100 ? 1 : 0).replace(/\.0$/, '');
      }
      var i = 0;
      while (i < units.length - 1 && bytes >= Math.pow(1024, i + 1)) i++;
      if (i && +said(i) >= 1024 && i < units.length - 1) i++;
      return (i ? said(i) : bytes) + '\u00a0' + units[i];
    }

    /* The words of a row of several events: {bits: [[tag, text]], sub}, or a line already made.
       The newest comes first in *items*. */
    function lotWords(items) {
      var top = items[0];
      var what = deedOf(top);
      var a = top.action;
      function of(name) { return items.filter(function (i) { return i.action === name; }); }
      /* A viewer's rows are all their own, so none names them. */
      function about(who, bits) {
        if (!data.admin) return [['b', cap(bits[0])]].concat(bits.slice(1).map(function (t) { return ['b', t]; }));
        return [['b', who]].concat(bits.map(function (t, n) { return [n ? 'b' : 'span', t]; }));
      }

      if (a === 'play') {
        var names = items.map(function (i) { return whoOf(i).name || 'A former user'; });
        var done = items.every(function (i) { return i.finished; });
        var eps = (top.episodes || []).length;
        /* The records of a row hold the same episodes in one order, but not all of them the names. */
        var labels = (top.episodes || []).map(function (e, n) {
          var named = items.filter(function (i) { return i.episodes[n].title; })[0];
          return named ? named.episodes[n].label : e.label;
        });
        var facts = top.media_type === 'movie' ? ['Film', String(top.year || '')] : [labels.join(', ')];
        if (eps > 1) facts = [];
        if (done && eps < 2) facts.push(top.runtime_text);
        if (!done) items.forEach(function (i, n) { facts.push(names[n] + ' ' + (i.finished ? 'finished' : i.summary || 'started')); });
        var verb = !done ? (eps > 1 ? 'played ' + eps + ' episodes of' : 'played') : eps > 1 ? 'watched ' + eps + ' episodes of' : 'finished';
        return { bits: [['b', listOf(names)], ['span', verb], ['b', top.line_title]], sub: dotted(facts) };
      }
      if (SIGNING.test(a) || CONFIRMING.test(a) || SIGN_FAILED.test(a)) {
        var from = {};
        items.forEach(function (i) { if (i.ip) from[i.ip] = true; });
        var places = Object.keys(from).length;
        var where = places > 1 ? 'from ' + places + ' addresses' : '';
        var since = 'First at ' + clock(momentOf(items[items.length - 1]));
        var tail = dotted([since, where]);
        var name = whoOf(top).name || 'A former user';
        if (SIGN_FAILED.test(a)) {
          var tried = triedName(top);
          if (a === 'sec:login.failed') {
            return { bits: [['span', 'Sign-in failed ' + times(items.length) + ' for'], tried ? ['b', tried] : ['span', 'unknown names']], sub: tail };
          }
          if (!tried) return { bits: [['span', 'Unknown names'], ['span', what.verb + ' ' + times(items.length)]], sub: tail };
          return { bits: about(tried, [what.verb + ' ' + times(items.length)]), sub: tail };
        }
        var ins = of('sec:login.success');
        if (CONFIRMING.test(a) || !ins.length) {
          var alike = items.every(function (i) { return i.action === a; });
          return { bits: about(name, [what.verb + (alike ? ' ' + times(items.length) : '')]), sub: tail };
        }
        /* The time beside the row is its newest event's, so a sign-in before that says its own. */
        var began = ins.length > 1 ? 'First at ' + clock(momentOf(ins[ins.length - 1])) : ins[0] !== top ? 'At ' + clock(momentOf(ins[0])) : '';
        var outs = of('sec:logout').length;
        return { bits: about(name, ['signed in' + (ins.length > 1 ? ' ' + times(ins.length) : '')]), sub: dotted([began, where, outs ? 'signed out ' + times(outs) : '']) };
      }
      if (STORY.test(a)) {
        var asked = items.filter(function (i) { return /^(re_)?downloaded$/.test(i.action); }).pop();
        var bad = items.slice(1).some(function (i) { return /^chosen_/.test(i.action); });
        var by = asked && asked !== top ? (data.admin ? (whoOf(asked).name || 'A former user') + ' asked at ' : 'Asked at ') + clock(momentOf(asked)) : '';
        return { line: lineOf(top, what), sub: dotted(['before' in top ? top.summary : '', by, bad ? 'a chosen copy was no good' : '']) };
      }
      var deed = { kept: 'kept', unkept: 'stopped keeping', scheduled: 'scheduled the deletion of' }[SAME_DEED[a]] || what.verb;
      var titles = [];
      items.forEach(function (i) {
        var key = i.line_title + '|' + (i.media_type || '') + '|' + (i.tmdb_id || i.tvdb_id || '');
        if (!titles.some(function (t) { return t.key === key; })) titles.push({ key: key, name: i.line_title });
      });
      var named = titles.map(function (t) { return t.name; });
      var some = named.length > 3 ? named.slice(0, 2).join(', ') + ' and ' + (named.length - 2) + ' more' : listOf(named);
      var one = titles.length === 1;
      var bytes = items.reduce(function (sum, i) { return sum + (/^(deleted|evicted)$/.test(i.action) && i.space_bytes || 0); }, 0);
      var why = a === 'evicted' ? whyOf(top) : '';
      return {
        bits: about(whoOf(top).name || 'A former user', [deed, one ? named[0] : named.length + ' titles']),
        sub: dotted([why || (one ? '' : some), bytes ? sizeText(bytes) + ' freed' : ''])
      };
    }

    /* What a row of several events says, to go in its summary. */
    function lotSummary(items) {
      var top = items[0];
      var what = deedOf(top);
      var words = lotWords(items);
      var line = words.line || el('span', 'hx-l1');
      (words.bits || []).forEach(function (b, i) {
        if (i) line.appendChild(document.createTextNode(' '));
        line.appendChild(marked(b[0], b[1]));
      });
      var msg = el('span', 'gl-row__t', line);
      if (words.sub) {
        var sub = marked('small', words.sub);
        sub.className = 'hx-l2';
        msg.appendChild(sub);
      }
      var two = items.slice(0, top.action === 'play' ? 2 : 1).map(function (i) {
        var w = whoOf(i);
        /* A failed sign-in is nobody's doing, but the account it was for has a face. */
        var tried = SIGN_FAILED.test(i.action) && people[triedName(i)];
        return face(tried ? tried.username : i.who.kind === 'system' ? '' : w.name || '?',
          tried ? tried.avatar : i.avatar, !tried && w.unsigned, 224);
      });
      return summaryOf(faces(two, markOf(what)), msg, items, timeOf(top));
    }

    /* Puts *nodes* in *parent* in this order, moving no node that is in its place. */
    function order(parent, nodes) {
      nodes.forEach(function (node, i) {
        if (parent.children[i] === node) return;
        /* Put in again, a node would fade in again. */
        node.classList.remove('hx-in');
        parent.insertBefore(node, parent.children[i] || null);
      });
    }

    /* Tells a day's events in rows. A row already shown stays, so what is open in it stays open. */
    function arrange(day) {
      var card = day.lastElementChild;
      var focused = card.contains(document.activeElement) ? document.activeElement : null;
      var recs = day.recs.slice().sort(function (a, b) { return b.at - a.at || a.n - b.n; });
      recs.forEach(function (r, i) { r.pos = i; });
      var claimed = [];
      var nodes = lotsOf(recs).map(function (lot) {
        if (lot.length === 1) {
          lot[0].lot = null;
          return lot[0].row;
        }
        var held = lot.map(function (r) { return r.lot; }).filter(function (l) { return l && claimed.indexOf(l) < 0; })[0];
        var node = held;
        if (!node) {
          node = opening('hist hist--lot', [el('div', 'ac-steps'), el('div', 'ac-acts')]);
          node.steps = node.querySelector('.ac-steps');
        }
        claimed.push(node);
        var ids = lot.map(function (r) { return r.item.id; }).join();
        if (node.getAttribute('data-lot') !== ids) {
          var summary = node.firstElementChild;
          empty(summary);
          var items = lot.map(function (r) { return r.item; });
          summary.append.apply(summary, lotSummary(items));
          var old = node.querySelector('.ac-steps').nextElementSibling;
          var acts = actions(items);
          old.parentNode.insertBefore(acts, old);
          old.remove();
          node.setAttribute('data-lot', ids);
        }
        /* One opened or held by the keyboard does not go out of sight inside a new row. */
        if (lot.some(function (r) { return (!held && isOpen(r.row)) || (focused && r.row.contains(focused)); })) setOpen(node, true);
        order(node.steps, lot.map(function (r) { r.lot = node; return r.row; }));
        return node;
      });
      order(card, nodes);
      Array.prototype.slice.call(card.children, nodes.length).forEach(function (n) { n.remove(); });
      if (focused && focused.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
    }

    /* --- the list --- */

    function dayName(at) {
      if (!at) return 'Day not known';
      var words = { weekday: 'long', day: 'numeric', month: 'long' };
      if (at.getFullYear() !== new Date().getFullYear()) words.year = 'numeric';
      return at.toLocaleDateString('en-GB', words).replace(',', '').replace(/(\d) (?=[A-Za-z])/, '$1\u00a0');
    }

    /* Lists those of the items that are not listed yet. Answers how many, and the row that tells the
       first of them. */
    function put(items, fresh) {
      var added = [];
      var days = [];
      items.forEach(function (item) {
        var id = String(item.id);
        if (Object.prototype.hasOwnProperty.call(seen, id)) return;
        seen[id] = true;
        lastRow = item;
        var at = momentOf(item);
        var name = dayName(at);
        var day = MM.dom.findByAttr(list, 'data-day', name);
        if (!day) {
          day = el('section', 'hx-day ac-day hx-in', [el('h3', 'gl-title hx-day__top', name), el('div', 'gl-group hx-card')]);
          day.setAttribute('data-day', name);
          day.recs = [];
          list.appendChild(day);
        }
        if (days.every(function (d) { return d.day !== day; })) days.push({ day: day, had: day.recs.length });
        var rec = { item: item, row: rowOf(item), at: at ? +at : 0, n: day.recs.length, lot: null, fresh: !!fresh && !known[id] };
        known[id] = true;
        day.recs.push(rec);
        added.push(rec);
      });
      days.forEach(function (d) {
        arrange(d.day);
        d.day.recs.slice(d.had).forEach(function (rec) {
          var alone = rec.lot && d.day.recs.every(function (r) { return r.lot !== rec.lot || r.n >= d.had; });
          var node = alone ? rec.lot : rec.row;
          if (rec.fresh) node.classList.add('is-fresh');
          else if (d.had) node.classList.add('hx-in');
        });
      });
      return { count: added.length, first: added.length ? added[0].lot || added[0].row : null };
    }

    function skelRows(n) {
      var card = el('div', 'gl-group hx-card');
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
        more.appendChild(skelRows(2));
        more.appendChild(button('gl-btn', 'Show earlier events', { 'data-hist-more': '' }));
        return;
      }
      if (!lastRow || filtered()) return;
      var at = momentOf(lastRow);
      var today = at && dayStart(at).getTime() === dayStart(new Date()).getTime();
      more.appendChild(el('p', 'ac-end', !at || today ? 'That is everything.' : 'That is everything, back to ' +
        at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: at.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' }) + '.'));
    }

    function countText() {
      if (!total) return '';
      return total.toLocaleString('en-GB') + ' event' + (total === 1 ? '' : 's');
    }

    /* The search, the filters and the count go when there is nothing to search. */
    function showTools(on) { tools.hidden = !on; }

    /* The count stands on the first day's line, and nowhere while there is none. */
    function placeSum() {
      var top = q('.hx-day__top', list);
      if (top) {
        if (sum.parentNode !== top) top.appendChild(sum);
        sum.hidden = false;
      } else {
        sum.hidden = true;
        list.parentNode.insertBefore(sum, list);
      }
    }

    function emptyList() {
      sum.hidden = true;
      list.parentNode.insertBefore(sum, list);
      empty(list);
      seen = {};
      lastRow = null;
    }

    /* The way to the newest events, when the list begins at a later page than the first. */
    function linkNewest(page) {
      var link = q('.hx-newest', root);
      if (link) link.remove();
      if (!(page > 1)) return;
      sum.appendChild(button('gl-link hx-newest', 'Show the newest', { 'data-hist-newest': '' }));
    }

    function signOf(items) {
      return items.map(function (i) { return i.id + ' ' + i.created_at + ' ' + i.summary; }).join('|');
    }

    function openIds() {
      return MM.dom.qa('.hist[open]', list).map(function (r) { return r.getAttribute('data-event') || r.getAttribute('data-lot'); });
    }

    /* The newest again, in silence: a reader further down, or in a row, is left where they are.
       *again* asks for them even then, and keeps what is open. */
    function freshen(again) {
      function read() {
        /* What is open inside a folded shared row is out of sight, and holds nothing. */
        var open = MM.dom.qa('.hist[open]', list).some(function (r) { return r.parentNode.classList.contains('hx-card'); });
        return scrollEl.scrollTop > 100 || open || list.contains(document.activeElement);
      }
      if (asking || (!again && (opened || pageAt || read())) || !scrollEl) return;
      var me = ask();
      var extra = pageAt ? { page: pageAt } : opened ? { event: opened } : {};
      MM.api.get(query(extra), { signal: me.signal }).then(function (res) {
        if (me.n !== asked) return;
        asking = null;
        if (signOf(res.items) !== listed && (again || !read())) {
          var open = openIds();
          show({ items: res.items, cursor: res.next_cursor, total: res.total, page: res.page }, true);
          MM.dom.qa('.hist', list).forEach(function (r) {
            if (open.indexOf(r.getAttribute('data-event') || r.getAttribute('data-lot')) >= 0) setOpen(r, true);
          });
        } else near();
      }, function () { if (me.n === asked) asking = null; });
    }

    function findSomething() {
      MM.you.close().then(function (yes) {
        var field = yes && document.querySelector('.watch-search input');
        if (field) window.setTimeout(function () { field.focus(); }, 300);
      });
    }

    function nothing(title, words, label, attr, main) {
      var attrs = {};
      attrs[attr] = '';
      var kids = [el('h3', '', title)];
      if (words) kids.push(el('p', '', words));
      kids.push(button('gl-btn' + (main ? ' gl-btn--main' : ''), label, attrs));
      return el('div', (words ? 'st-none' : 'ac-none') + ' hx-in', kids);
    }

    function show(page, fresh) {
      emptyList();
      listed = signOf(page.items);
      cursor = page.cursor;
      total = page.total || 0;
      list.classList.remove('is-old');
      list.removeAttribute('aria-busy');
      var none = !put(page.items, fresh).count;
      showTools(filtered() || !none);
      clearAllBtn.hidden = none || !filtered();
      MM.dom.setText(count, countText());
      foot();
      if (none && filtered()) {
        list.appendChild(nothing('Nothing matches', '', 'Clear search and filters', 'data-hist-clear'));
        said.textContent = 'Nothing matches';
      } else if (none) {
        list.appendChild(nothing('Nothing yet', 'What you watch and ask for shows here.', 'Find something to watch', 'data-hist-find', true));
      } else {
        said.textContent = '';
      }
      var row = opened && MM.dom.findByAttr(list, 'data-event', opened);
      if (row) {
        var lot = row.parentNode.closest('.hist--lot');
        if (lot) setOpen(lot, true);
        setOpen(row, true);
        if (!fresh && row.scrollIntoView) row.scrollIntoView({ block: 'center', behavior: 'auto' });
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
      near();
    }

    function skeleton() {
      emptyList();
      listed = null;
      empty(more);
      list.classList.remove('is-old');
      list.setAttribute('aria-busy', 'true');
      list.appendChild(el('section', 'hx-day ac-day', [el('h3', 'gl-title hx-day__top', el('i', 'skel')), skelRows(8)]));
    }

    function failed() {
      emptyList();
      listed = null;
      empty(more);
      cursor = null;
      list.classList.remove('is-old');
      list.removeAttribute('aria-busy');
      var note = MM.parts.note({
        title: 'Activity did not load', text: 'Couldn’t reach mediaman. Nothing is lost.',
        action: { label: 'Try again', onPress: function () { retry(); } }
      });
      note.setAttribute('role', 'alert');
      list.appendChild(note);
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
        var added = put(res.items);
        var held = more.contains(document.activeElement);
        foot();
        if (added.count) said.textContent = added.count + ' more event' + (added.count === 1 ? '' : 's') + (cursor ? '' : ', the last');
        var last = list.lastElementChild;
        var next = (added.first || last && last.lastElementChild.lastElementChild).querySelector('.hist-sum');
        if ((byHand || held) && next) next.focus({ preventScroll: !byHand });
        near();
      }, function () {
        if (me.n !== asked) return;
        asking = null;
        loadingMore = false;
        var held = more.contains(document.activeElement);
        empty(more);
        var fail = el('div', 'hx-fail', [el('span', '', 'The earlier events did not load.'),
          button('gl-btn', 'Try again', { 'data-hist-more': '' })]);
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

    /* The pane's scroller may come only once it is shown. */
    function bindScroll() {
      var sc = scroller();
      if (!sc || sc === scrollEl) return;
      if (scrollEl) scrollEl.removeEventListener('scroll', near);
      scrollEl = sc;
      sc.addEventListener('scroll', near, { passive: true });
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

    function showFind() {
      clearFind.hidden = !input.value;
      search.classList.toggle('has-q', !!input.value);
    }

    function chips() {
      var had = document.activeElement && document.activeElement.getAttribute ? document.activeElement.getAttribute('data-menu') : null;
      empty(chipsBox);
      ['action', 'user', 'title', 'date'].forEach(function (k) {
        if (k === 'user' && !data.admin) return;
        var label = chipLabel(k);
        chipsBox.appendChild(button('ac-chip' + (label ? ' is-set' : ''), el('span', '', label || NAMES[k]), {
          'data-menu': k, 'aria-haspopup': 'dialog', 'aria-expanded': 'false', 'aria-label': NAMES[k] + (label ? ': ' + label : '')
        }));
      });
      if (had) focusChip(had);
      input.setAttribute('placeholder', data.admin ? 'Search people, titles and events' : 'Search your activity');
      showFind();
    }

    function focusChip(k) {
      var b = MM.dom.findByAttr(chipsBox, 'data-menu', k);
      if (b) b.focus({ preventScroll: true });
    }

    /* The list's top, when the reader is further down. */
    function toTop() {
      var sc = scroller();
      if (sc && sc.scrollTop > 0) sc.scrollTo({ top: 0 });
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

    function eventsOf(n) { return n.toLocaleString('en-GB') + (n === 1 ? ' event' : ' events'); }

    function countOf(n) {
      var small = el('small');
      if (n != null) small.textContent = eventsOf(n);
      return small;
    }

    function option(k, value, label, small) {
      var words = el('span', 'n', [el('span', 'hx-opt__name', label), small]);
      var o = button('hx-opt', [icon('i-check', 'tick'), words], { role: 'menuitemradio', 'aria-checked': String(F[k] === value), 'data-k': k, 'data-v': value });
      return o;
    }

    function userOptions() {
      return [option('user', '', 'Everybody')].concat(data.people.map(function (p) {
        var you = p.kind === 'account' && p.username === data.me ? ' (you)' : '';
        return option('user', p.value, nameOf(p) + you, countOf());
      }));
    }

    function actionOptions() {
      return [option('action', '', 'All types')].concat(data.actions.map(function (a) {
        return option('action', a[0], a[1], countOf());
      }));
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
          small.textContent = eventsOf(o.count);
          small.classList.add('hx-in');
        });
      });
    }

    /* The titles with the most events, of those the text typed is in: at once of those this menu
       has had, then of all. */
    function titleMenu(scroll, field) {
      var none = el('p', 'hx-none');
      var had = titlesOf && titlesOf.question === query() ? titlesOf.options : [];
      var wait = null;
      none.setAttribute('role', 'status');

      function show(options) {
        var active = document.activeElement;
        var at = active && scroll.contains(active) ? active.getAttribute('data-v') : null;
        var top = scroll.scrollTop;
        empty(scroll);
        if (!field.value.trim()) scroll.appendChild(option('title', '', 'All titles'));
        options.forEach(function (o) {
          scroll.appendChild(option('title', o.value, o.label, countOf(o.count)));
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
          if (!had.some(function (k) { return k.value === o.value; })) had = had.concat(o);
        });
      }

      function failed(byHand) {
        MM.dom.qa('.hx-opt-skel', scroll).forEach(function (s) { s.remove(); });
        say('The titles did not load.');
        var again = button('gl-btn', 'Try again', { 'data-titles-retry': '' });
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
              had = res.options;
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
        else if (had.length) {
          var held = had.filter(function (o) { return o.label.toLowerCase().indexOf(low) >= 0; });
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
      var show = el('button', 'gl-btn gl-btn--main', 'Show these days');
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
      scroll.appendChild(option('date', '', 'All days'));
      Object.keys(DATES).forEach(function (d) { scroll.appendChild(option('date', d, DATES[d])); });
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
      if (find) titleMenu(scroll, find);
      var r = btn.getBoundingClientRect();
      var left = Math.max(12, Math.min(r.left, document.documentElement.clientWidth - 312));
      /* The veil covers what the menu is placed in, which a pane drawn as glass makes its own. */
      var origin = veil.getBoundingClientRect();
      menu.style.left = left - origin.left + 'px';
      menu.style.top = r.bottom + 8 - origin.top + 'px';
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
      /* The panel would take Escape for a step back. */
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeMenu(true); return; }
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
      /* A shared row folded over the event the address opens takes its link away. */
      var id = !isOpen(row) && opened && MM.dom.findByAttr(row, 'data-event', opened) ? opened : row.getAttribute('data-event');
      /* Only what is recorded has a number to link to; a sitting has not. */
      if (!/^\d+$/.test(id)) return;
      if (isOpen(row)) opened = id;
      else if (opened === id) opened = null;
      else return;
      go('replace');
    }

    function toggle(row) {
      setOpen(row, !isOpen(row));
      syncEvent(row);
      if (!isOpen(row)) near();
    }

    function onCopy(btn) {
      var row = btn.closest('.hist');
      var records = row.classList.contains('hist--lot') ? MM.dom.qa('.ac-steps .hist', row) : [row];
      var text = records.map(function (record) {
        return Array.prototype.map.call(record.querySelectorAll('.hist-field'), function (f) {
          var dd = f.querySelector('dd');
          var utc = dd.getAttribute('title');
          return f.querySelector('dt').textContent + ': ' + dd.textContent + (utc ? ' (' + utc + ')' : '');
        }).join('\n');
      }).join('\n\n');
      MM.dom.copyText(text).then(function () {
        btn.focus();
        MM.parts.say('Details copied.');
      }, function () {
        btn.focus();
        MM.parts.say('Couldn’t copy. Select the text and copy it by hand.', { error: true });
      });
    }

    /* --- wiring --- */

    root.addEventListener('click', function (e) {
      /* Within the list alone: the pane's view holds a data-title of its own. */
      function hit(sel) {
        var n = e.target.closest(sel);
        return n && root.contains(n) ? n : null;
      }
      var b;
      if ((b = hit('.hist-sum'))) toggle(b.parentNode);
      else if ((b = hit('[data-hist-copy]'))) onCopy(b);
      else if ((b = hit('[data-menu]'))) openMenu(b.getAttribute('data-menu'), b);
      else if ((b = hit('[data-title]'))) choose('title', b.getAttribute('data-title'));
      else if ((b = hit('[data-user]'))) choose('user', b.getAttribute('data-user'));
      else if (hit('[data-hist-newest]')) change(false);
      else if (hit('[data-hist-clear]')) clearAll();
      else if (hit('[data-hist-find]')) findSomething();
      else if (hit('[data-hist-more]')) {
        var failing = q('.hx-fail', more);
        if (failing) {
          foot();
          q('[data-hist-more]', more).focus({ preventScroll: true });
        }
        loadMore(true);
      } else if (hit('.ac-x')) {
        input.value = '';
        searchNow();
        showFind();
        input.focus({ preventScroll: true });
      }
    });

    menu.addEventListener('click', function (e) {
      var b = e.target.closest('.hx-opt');
      if (b) choose(b.getAttribute('data-k'), b.getAttribute('data-v'));
      else if (e.target.closest('[data-menu-close]')) closeMenu(true);
    });
    menu.addEventListener('keydown', menuKeys);
    veil.addEventListener('click', function () { closeMenu(true); });

    q('form.ac-search', root).addEventListener('submit', function (e) {
      e.preventDefault();
      searchNow();
    });
    input.addEventListener('input', function () {
      showFind();
      window.clearTimeout(typed);
      typed = window.setTimeout(searchNow, TYPING_MS);
    });
    input.addEventListener('blur', function () { typing = false; });
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || !input.value) return;
      e.preventDefault();
      e.stopPropagation();
      input.value = '';
      showFind();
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

    /* The shell's address moves with Back and with links; the list follows it while it is shown.
       Answers whether it had moved. */
    function follow() {
      if (here() === at) return false;
      at = here();
      window.clearTimeout(typed);
      typing = false;
      closeMenu(false);
      readAddress();
      input.value = F.q;
      chips();
      load(false);
      return true;
    }
    document.addEventListener('mm:you-shown', function (e) {
      if (!e.detail || e.detail.group !== 'activity') return;
      bindScroll();
      if (!follow()) {
        near();
        freshen(e.detail.again);
      }
    });
    document.addEventListener('mm:you-hidden', function (e) {
      if (!e.detail || e.detail.group !== 'activity') return;
      window.clearTimeout(typed);
      input.value = F.q;
      showFind();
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
    else show({ items: data.items, cursor: data.cursor, total: data.total, page: data.page });
  }

  /* Once for each Activity pane, however often the script runs. */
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
