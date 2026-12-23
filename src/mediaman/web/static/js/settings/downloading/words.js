/**
 * settings/downloading/words.js — what the Downloading page says for each code the server
 * gives: a problem's, a row's state, a real download's. Text only, no page and no request,
 * so another page can load it alone. A code it does not know shows the server's own words.
 *
 *   W.problem(p, data, {again})  → {title, text, todo, brief, nav, short, tone, lead: [tone, word],
 *                                   form, acts: [[verb:arg, label, look]], to}
 *   W.tone(p)                    → the colour of a problem wherever it shows
 *   W.indexerLine(indexer, data), W.nzbgetLine(data), W.libraryLine(library, data) → [tone, text]
 *   W.run(run, data)             → {tone, lead, title, text, more, choose, open}
 *
 * A form is {field: 'secret'|'url'|'path', label, value, help, submit, confirm, save, again}:
 * `save` names what a send writes, `again` what to say when the check after it still fails.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var BASE = 'settings/downloading';
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
    'September', 'October', 'November', 'December'];
  var KINDS = { movie: 'Films', tv: 'TV', anime: 'Anime' };
  var KEYS_WHY = 'Your password makes sure nobody else can send your keys somewhere else.';
  var KEY_AGAIN = 'Refused again. Copy the whole key, with nothing before or after it.';
  var NO_SITE = 'Nothing by that name. Check the spelling.';
  var SILENT = 'Still no answer there.';
  var BARRED = 'mediaman doesn’t connect to that address.';
  var STOP_RENAMING = 'In NZBGet, under Settings, Download queue, set RenameAfterUnpack to no. Save, then reload NZBGet.';

  /* ── Small parts ── */

  function host(url) {
    try { return new window.URL(url).host || String(url || ''); } catch (e) { return String(url || ''); }
  }

  function short(name) {
    var n = String(name || '');
    if (n.length <= 40) return n;
    var cut = n.slice(0, 38);
    var space = cut.lastIndexOf(' ');
    return (space > 18 ? cut.slice(0, space) : cut) + '…';
  }

  function list(words) {
    return words.length < 2 ? words.join('') : words.slice(0, -1).join(', ') + ' and ' + words[words.length - 1];
  }

  function number(n) { return Number(n).toLocaleString('en-GB'); }
  /* A run tries few files, so it says their number in words. */
  function files(n) { return (['two', 'three'][n - 2] || number(n)) + ' files'; }
  function count(n, word) { return number(n) + ' ' + word + (n === 1 ? '' : 's'); }

  /* A day the server names, "2027-01-03", as it stands: no time zone moves it. */
  function date(iso) {
    var at = String(iso).split('-').map(Number);
    return at[2] + ' ' + MONTHS[at[1] - 1] + ' ' + at[0];
  }

  /* A moment, in the reader's own time. */
  function clock(iso) {
    return new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  }

  function dayOf(iso) {
    var d = new Date(iso);
    return d.getDate() + ' ' + MONTHS[d.getMonth()];
  }

  /* "13:04", with its day once that is not today. */
  function since(iso, now) {
    var then = new Date(iso);
    return clock(iso) + (then < new Date(now) && then.toDateString() !== new Date(now).toDateString() ? ' on ' + dayOf(iso) : '');
  }

  /* "at 13:04", with the day before it once it is not today. */
  function at(iso, now) {
    var then = new Date(iso);
    var today = new Date(now);
    var far = then < today && then.toDateString() !== today.toDateString();
    return (far ? 'on ' + dayOf(iso) + ' ' : '') + 'at ' + clock(iso);
  }

  function ago(iso, now) {
    var minutes = Math.round((new Date(now) - new Date(iso)) / 60000);
    if (minutes < 1) return 'just now';
    if (minutes < 60) return minutes + ' min ago';
    if (minutes < 1440) return Math.floor(minutes / 60) + ' h ago';
    return 'on ' + dayOf(iso);
  }

  function duration(seconds) {
    var s = Math.round(seconds);
    if (s < 60) return s + ' s';
    return Math.floor(s / 60) + ' min' + (s % 60 ? ' ' + (s % 60) + ' s' : '');
  }

  function kindsOf(p) {
    return list((p.kinds || []).map(function (k) { return k === 'movie' ? 'films' : k === 'tv' ? 'TV' : k; }));
  }

  function cap(text) { return text.charAt(0).toUpperCase() + text.slice(1); }

  /* Each folder of a problem once: TV and anime may share one. */
  function foldersOf(p) {
    var each = (p.folders || []).map(function (f) { return f[1]; })
      .filter(function (path, i, all) { return all.indexOf(path) === i; });
    return each.length ? each : p.path ? [p.path] : [];
  }

  function indexerOf(p, data) {
    return (data.indexers || []).filter(function (i) { return i.id === p.id; })[0] || {};
  }

  function ranOut(days) {
    if (days < 0) return 'Ran out ' + count(-days, 'day') + ' ago';
    return days === 0 ? 'Runs out today' : 'Runs out in ' + count(days, 'day');
  }

  /* ── The parts of a problem ── */

  function check(what, label, look) { return ['check:' + what, label, look || 'primary']; }
  function go(view, label, look) { return ['go:' + view, label, look || 'primary']; }

  function form(field, label, value, help, confirm, save, again, why) {
    return { field: field, label: label, value: value || '', help: help || '', submit: 'Save and check',
      confirm: { title: confirm, descText: why || KEYS_WHY }, save: save, again: again };
  }

  function password(data, help, again) {
    var client = data.nzbget || {};
    return form('secret', 'Password for ' + (client.username || 'NZBGet'), '', help, 'Save the new password?',
      'nzbget_password', again);
  }

  function nzbUrl(data, again) {
    return form('url', 'NZBGet’s address', (data.nzbget || {}).url, '', 'Save the new address?', 'nzbget_url', again);
  }

  /* One indexer's problem: its name, its site, and whether the others carry on. */
  function idx(p, data) {
    var row = indexerOf(p, data);
    var name = short(p.name || row.name || 'This indexer');
    return {
      row: row,
      name: name,
      site: row.base_url ? host(row.base_url) : name,
      rest: p.level !== 'stop' && (data.indexers || []).length > 1 ? ' Your other indexers carry on.' : ''
    };
  }

  function keyForm(p, data, label) {
    return form('secret', label, '', 'It’s on your account page at ' + idx(p, data).site + '.', 'Save the new key?',
      'indexer_key', KEY_AGAIN);
  }

  function addressForm(p, data, again) {
    var row = idx(p, data).row;
    var path = p.what === 'path' && row.api_path ? row.api_path : '';
    return form('url', 'Its address', (row.base_url || '') + path, '', 'Save the new address?', 'indexer_url', again);
  }

  function expiry(p, data) {
    var it = idx(p, data);
    var days = p.days;
    var words = ranOut(days);
    var sound = ['ok', 'new', 'indexer_expiring', 'indexer_expired'].indexOf(it.row.state) !== -1;
    return {
      title: it.name + ' ' + words.charAt(0).toLowerCase() + words.slice(1),
      short: words,
      nav: days < 0 ? 'An indexer has run out' : 'An indexer runs out soon',
      text: days < 0 ? (sound ? 'It still answers, but may stop at any time. ' : 'It may stop at any time. ') +
        'Renew it on their site first.'
        : (it.row.expires_on ? 'Paid until ' + date(it.row.expires_on) + '. ' : '') + 'Renew it on their site first.',
      acts: [['renew:' + p.id, 'Renewed for a year', 'primary'], ['date:' + p.id, 'Another date', 'ghost']]
    };
  }

  /* A problem of a library's folder or category: its page is that of the first kind named. */
  function folder(p, title, text, more) {
    return Object.assign({ title: title, text: text, to: BASE + '/library-' + ((p.kinds || [])[0] || 'movie') }, more);
  }

  /* A folder that is empty waits for a yes, not for a disk: *p.asks* is {folder, page,
   * unwritable}, the last where the yes was given and the folder could not be written to. */
  function emptyFolder(p) {
    var title = p.asks.unwritable ? 'mediaman can’t write to the ' + p.asks.folder + ' folder. Check its permissions.'
      : 'The ' + p.asks.folder + ' folder is empty. Say whether its disk is connected.';
    return folder(p, title, p.text,
      { to: p.asks.page, acts: [go(p.asks.page, 'Open the library'), check('all', 'Check again', 'ghost')] });
  }

  function alone(title, text, more) { return Object.assign({ title: title, text: text }, more); }

  var PROBLEMS = {
    not_started: function () {
      return alone('Downloading didn’t start', 'Restart mediaman; its log says why.', { to: null });
    },

    no_nzbget: function () {
      return alone('Start with NZBGet',
        'It’s the program that does the downloading. Install it and give it your news server first, then connect it here.',
        { acts: [go(BASE + '/nzbget', 'Connect NZBGet')], to: BASE + '/nzbget' });
    },
    no_indexer: function (p, data) {
      return alone(data.nzbget ? 'Now add an indexer' : 'Then add an indexer',
        'Indexers are the sites mediaman searches. You need at least one; most ask for a yearly fee.',
        { acts: [go(BASE + '/indexer-new', 'Add an indexer')], to: BASE + '/indexer-new' });
    },
    no_folders: function (p, data) {
      // The folders are those of Plex's libraries, so there are none to choose without it.
      if (p.what === 'plex') {
        return alone(data.nzbget ? 'Now connect Plex' : 'Then connect Plex',
          'mediaman files films and shows into the folders of your Plex libraries, and Plex isn’t connected yet.',
          { acts: [go('settings/integrations/plex', 'Connect Plex')], to: 'settings/integrations/plex' });
      }
      return alone('Choose where films and shows go',
        'mediaman needs a library folder to file them into. TV and anime can share one.',
        { acts: [go('settings/files', 'Choose folders')], to: 'settings/files' });
    },
    no_tmdb: function () {
      return alone('New titles can’t be asked for yet',
        'mediaman needs a TMDB key to look titles up. What you already wanted still downloads.',
        { acts: [go('settings/integrations', 'Open Integrations')], to: 'settings/integrations' });
    },

    nzbget_off: function () {
      return alone('NZBGet is switched off here', 'mediaman sends it nothing until you switch it on again.',
        { acts: [['switch-nzb', 'Switch it on', 'primary']] });
    },
    indexers_off: function (p, data) {
      var first = (data.indexers || [])[0];
      return alone('No indexer is switched on', 'mediaman has nowhere to look until you switch one on.', {
        nav: 'No indexer is switched on',
        acts: first ? [['switch-idx:' + first.id, data.indexers.length > 1 ? 'Switch the first one on' : 'Switch it on', 'primary']] : [],
        to: first ? BASE + '/indexer-' + first.id : BASE + '/indexer-new'
      });
    },

    nzbget_down: function (p, data, opts) {
      return alone('NZBGet isn’t answering',
        (p.since ? 'It last answered ' + at(p.since, data.now) : 'It worked before') +
        ', so the fault is with NZBGet and nothing here needs changing.', {
          todo: (opts.again ? 'Still no answer just now. ' : '') +
            'Start NZBGet on the machine it runs on. mediaman tries again with each download.',
          brief: 'The fault is with NZBGet.' + (p.since ? ' It last answered ' + at(p.since, data.now) + '.' : ''),
          acts: [check('nzbget', 'Try now'), go(BASE + '/nzbget', 'NZBGet settings', 'ghost')]
        });
    },
    nzbget_never: function (p, data) {
      return alone('Nothing answers at this address',
        'It has never answered, so either the address is wrong or NZBGet isn’t running yet.',
        { form: nzbUrl(data, SILENT) });
    },
    nzbget_address: function (p, data) {
      if (p.what === 'refused') {
        return alone('mediaman may not connect there',
          'That is an address mediaman never sends a password to. Use the one NZBGet has on your network.',
          { form: nzbUrl(data, BARRED) });
      }
      return alone('There is no machine by that name', 'The address has a slip in it.', { form: nzbUrl(data, NO_SITE) });
    },
    nzbget_login: function (p, data) {
      if (p.what === 'add_only') {
        return alone('This NZBGet login can only add downloads',
          'mediaman must also read the queue and history. Use NZBGet’s main login, the ControlUsername under Settings, Security.',
          { acts: [go(BASE + '/nzbget', 'NZBGet settings')] });
      }
      return alone('NZBGet refuses the login', 'NZBGet itself is running. ' +
        (p.worked ? 'Its password was probably changed.' : 'The user name or password isn’t right.'),
        { form: password(data, 'It’s in NZBGet under Settings, Security, as ControlPassword.',
          'Refused again. It’s the main login’s password, not the add-only one.') });
    },
    nzbget_password_unreadable: function (p, data) {
      return alone('NZBGet’s password is needed again', 'mediaman can no longer open the one it saved.',
        { form: password(data, '', 'Refused. It’s in NZBGet under Settings, Security, as ControlPassword.') });
    },
    nzbget_no_history: function () {
      return alone('NZBGet forgets what it has finished',
        'mediaman finds finished files through NZBGet’s history, and that is switched off.', {
          todo: 'In NZBGet, under Settings, Download queue, set KeepHistory to 30. Save, then reload NZBGet.',
          acts: [check('nzbget', 'Check again'), ['visit', 'Open NZBGet', 'ghost']]
        });
    },
    nzbget_paused: function (p) {
      if (p.what === 'space') {
        return alone('NZBGet is paused while the disk is full', 'It goes on by itself once there is room.');
      }
      // A pause of what follows a download, which Resume does not end.
      if (p.what === 'post') {
        return alone('NZBGet isn’t finishing its downloads',
          'It has paused what it does after a download, so nothing is filed. Its settings may hold an error.', {
            todo: 'Look them over in NZBGet, and resume it there.',
            acts: [['visit', 'Open NZBGet', 'primary'], ['check:nzbget', 'Check again', 'ghost']]
          });
      }
      return alone('NZBGet is paused', 'It is paused, so everything mediaman sends waits there.',
        { acts: [['resume', 'Resume', 'primary']] });
    },
    nzbget_no_news: function () {
      return alone('NZBGet has no news server yet',
        'Without one it has nowhere to download from. Get an account with a Usenet provider.', {
          todo: 'Then enter its details in NZBGet under Settings, News-Servers.',
          acts: [['visit', 'Open NZBGet', 'primary'], check('nzbget', 'Check again')]
        });
    },
    nzbget_news_server: function () {
      return alone('NZBGet gets nothing from its news server',
        'The account may have ended, or the server refuses its login. mediaman goes on by itself once a download gets through.', {
          todo: 'Check it in NZBGet under Settings, News-Servers. Once it is put right, check again and mediaman tries its downloads once more.',
          acts: [check('nzbget', 'Check again'), ['visit', 'Open NZBGet', 'ghost']]
        });
    },
    nzbget_news_unproven: function () {
      return alone('The news server isn’t proven yet', 'The next download will show whether it works.');
    },
    nzbget_renames: function (p, data) {
      var can = !!(data.nzbget && data.nzbget.can_stop_renaming);
      return alone('NZBGet can lose episodes from a season pack',
        'It gives files with scrambled names the name of the download. In a pack, that is one name for every episode, ' +
        'and each one replaces the last. mediaman names files itself, so NZBGet need not.', {
          nav: 'NZBGet can lose episodes',
          todo: can ? 'mediaman can switch that off: it writes NZBGet’s settings and restarts NZBGet.' : STOP_RENAMING,
          acts: can ? [['stop-renaming', 'Switch it off for me', 'primary'], ['visit', 'Open NZBGet', 'ghost']]
            : [check('nzbget', 'Check again'), ['visit', 'Open NZBGet', 'ghost']]
        });
    },
    nzbget_second: function (p, data) {
      return alone('Two NZBGets came over', '',
        { brief: data.nzbget ? 'mediaman uses ' + host(data.nzbget.url) + '.' : '' });
    },

    indexer_key: function (p, data) {
      var it = idx(p, data);
      return alone(it.name + ' refuses your key', 'The site answers, so the address is right. ' +
        (p.worked ? 'The key was probably changed there.' : 'That key isn’t right. Copy the whole key.'),
        { short: 'Refuses your key', form: keyForm(p, data, 'New API key') });
    },
    indexer_key_unreadable: function (p, data) {
      var it = idx(p, data);
      return alone(it.name + ' needs its key again',
        it.row.has_key === false ? 'No key is saved for it.' : 'mediaman can no longer open the one it saved.',
        { short: 'Needs its key again', form: keyForm(p, data, 'API key') });
    },
    indexer_address: function (p, data) {
      var it = idx(p, data);
      if (p.what === 'path') {
        return alone(it.site + ' has nothing at that path', 'The site answers, but not there. Check the address.',
          { form: addressForm(p, data, 'Still nothing there. Check the address.') });
      }
      if (p.what === 'refused') {
        return alone('mediaman may not connect to ' + it.site, 'That is an address mediaman never sends a key to.',
          { form: addressForm(p, data, BARRED) });
      }
      return alone('There is no site called ' + it.site,
        p.worked ? 'It answered before, and its name has not been found for a day. It may have moved: check the address.'
          : 'The address has a slip in it.',
        { form: addressForm(p, data, NO_SITE) });
    },
    indexer_never: function (p, data) {
      return alone('Nothing answers at ' + idx(p, data).site,
        'It has never answered, so the address may be wrong, or the site is down.',
        { form: addressForm(p, data, SILENT) });
    },
    indexer_down: function (p, data, opts) {
      var it = idx(p, data);
      var next = p.until ? 'mediaman tries it again at ' + clock(p.until) + '.' : 'It is tried again with the next search.';
      return alone(it.name + ' isn’t answering',
        (p.since ? 'It worked until ' + since(p.since, data.now) : 'It worked before') +
        ', so the fault is on their side and nothing here needs changing.', {
          todo: (opts.again ? 'Still no answer just now. ' : '') + next + it.rest,
          brief: 'The fault is on their side.' + (p.until ? ' Next try at ' + clock(p.until) + '.' : ''),
          acts: [check('indexer:' + p.id, 'Try now', p.level === 'stop' ? 'primary' : 'secondary')]
        });
    },
    indexer_limited: function (p, data) {
      var it = idx(p, data);
      var on = p.until ? 'It goes on by itself ' + at(p.until, data.now) + '.' : 'It goes on by itself.';
      return alone(it.name + ' has had enough for now', 'The site’s own limit is used up. ' + on + it.rest,
        { brief: on, nav: 'At its limit', acts: [go(BASE + '/indexer-new', 'Add another indexer', 'secondary')] });
    },
    indexer_used_up: function (p, data) {
      var it = idx(p, data);
      var spent = p.what === 'downloads' ? 'downloads' : 'searches';
      var limit = it.row[p.what === 'downloads' ? 'daily_grab_limit' : 'daily_query_limit'];
      var on = p.until ? 'It goes on by itself ' + at(p.until, data.now) + '.' : 'It goes on by itself.';
      return alone(it.name + ' is used up for today',
        (limit ? 'All ' + number(limit) + ' of today’s ' + spent + ' are spent. ' : 'Today’s ' + spent + ' are spent. ') +
        on + it.rest,
        { brief: on, nav: 'Used up for today', acts: [go(BASE + '/indexer-new', 'Add another indexer', 'secondary')] });
    },
    indexer_fault: function (p, data) {
      var it = idx(p, data);
      return alone(it.name + ' isn’t working', p.text,
        { brief: p.text, acts: [check('indexer:' + p.id, 'Try now')] });
    },
    indexer_expiring: expiry,
    indexer_expired: expiry,

    category_missing: function (p, data) {
      var all = p.level === 'stop';
      var several = (p.kinds || []).length > 1;
      var can = !!(data.nzbget && data.nzbget.can_add_categories);
      var page = BASE + '/library-' + ((p.kinds || [])[0] || 'movie');
      return folder(p, all ? 'NZBGet doesn’t know your libraries yet' : 'NZBGet has no place for ' + kindsOf(p),
        'It needs a category for ' + (several ? 'each one' : 'it') + ', so it knows where to put the files. ' +
        (can ? 'mediaman can add ' + (several ? 'them' : 'it') + ': that writes NZBGet’s settings and restarts NZBGet.'
          : 'Add ' + (several ? 'them' : 'it') + ' in NZBGet.'), {
          acts: can ? [['cats:' + (p.kinds || []).join(','), several ? 'Add them for me' : 'Add it for me', 'primary'],
            go(page, 'Show me how', 'ghost')] : [go(page, 'Show me how')]
        });
    },
    folder_unseen: function (p) {
      var title = 'mediaman can’t see NZBGet’s folder';
      if (!p.path) return folder(p, title, p.text);
      return folder(p, title, 'NZBGet puts finished files in ' + p.path + '. mediaman sees that folder under another name.', {
        form: form('path', 'What mediaman calls ' + p.path, '', 'mediaman looks for it before it saves.',
          'Save this folder name?', 'mapping', 'Still not the folder NZBGet means. Check the path.',
          'Your password makes sure nobody else can redirect your files.')
      });
    },
    not_writable: function (p) {
      return folder(p, 'mediaman can’t write to a library folder',
        'It can’t write to ' + (p.path || 'it') + ', so nothing finished can be filed there.', {
          todo: 'Give it the right to write to that folder where mediaman is installed, then restart it.',
          acts: [check('all', 'Check again')]
        });
    },
    // Finished downloads of several titles that could not be put in the library for one cause.
    cannot_file: function (p) {
      if (p.what === 'not_unpacked') {
        return folder(p, 'NZBGet doesn’t unpack what it downloads', 'So nothing gets into the library.', {
          todo: 'Switch Unpack on in NZBGet, under Settings, Unpack. Save, then reload NZBGet.',
          acts: [check('all', 'Check again'), ['visit', 'Open NZBGet', 'ghost']]
        });
      }
      if (p.what === 'no_folder') {
        return folder(p, 'Finished downloads have no folder to go through',
          'A folder they go through can’t be used, so nothing gets into the library.', {
            todo: 'Check NZBGet’s category folders and that the disk is connected.',
            acts: [check('all', 'Check again')]
          });
      }
      if (p.what === 'not_writable') {
        return folder(p, 'mediaman can’t write to ' + (p.path || 'the library folder'),
          'So finished downloads don’t get into the library there.', {
            todo: 'Check the disk and the folder’s permissions.',
            acts: [check('all', 'Check again')]
          });
      }
      return folder(p, 'Finished downloads can’t be put in the library', 'Nothing new gets into the library.', {
        todo: 'Check the library’s disk, and the folder NZBGet and mediaman share.',
        acts: [check('all', 'Check again')]
      });
    },
    folder_slow: function (p) {
      var folders = (p.kinds || []).length > 1 ? ' folders' : ' folder';
      var paths = foldersOf(p);
      var many = paths.length > 1;
      return folder(p, (many ? 'The disks of the ' : 'The disk of the ') + (kindsOf(p) || 'library') + folders +
        (many ? ' are' : ' is') + ' slow to answer',
        'mediaman could not look at ' + (list(paths) || 'it') + ' in time, so it can’t say whether files can go there.', {
          todo: many ? 'Check that the disks are connected and running. If they were asleep, check again in a moment.'
            : 'Check that the disk is connected and running. If it was asleep, check again in a moment.',
          acts: [check('all', 'Check again')]
        });
    },
    folder_checking: function (p, data) {
      var folders = (p.kinds || []).length > 1 ? ' folders' : ' folder';
      var named = 'the ' + (kindsOf(p) || 'library') + folders;
      var paths = foldersOf(p);
      var many = paths.length > 1;
      var where = list(paths) || 'it';
      // The page has stopped asking by itself.
      if (data.gaveUp) {
        return folder(p, 'No answer yet from the ' + (many ? 'disks' : 'disk') + ' of ' + named,
          'mediaman stopped asking about ' + where + '. Check that the ' + (many ? 'disks are' : 'disk is') +
          ' connected and running.', { acts: [check('all', 'Check again')] });
      }
      return folder(p, 'Still checking ' + named,
        (many ? 'The disks have' : 'The disk has') + ' not answered for ' + where + ' yet. ' +
        (many ? 'They' : 'It') + ' may be waking up.', { acts: [check('all', 'Check again')] });
    },
    folder_missing: function (p) {
      if (p.asks) return emptyFolder(p);
      if (p.what === 'away') {
        return folder(p, 'A library folder isn’t connected', p.text, { acts: [check('all', 'Check again')] });
      }
      return folder(p, 'A library folder is missing', 'mediaman can’t find ' + (p.path || 'it') + '.', {
        todo: 'Check that the disk is there, or choose another folder.',
        acts: [check('all', 'Check again'), go('settings/files', 'Choose folders', 'ghost')]
      });
    },
    library_away: function (p) {
      if (p.asks) return emptyFolder(p);
      // The server's words name the folder and what brings it back.
      var other = p.what === 'other';
      return folder(p, 'mediaman can’t reach ' + (other ? 'another ' : 'the ') + (kindsOf(p) || 'library') + ' folder', p.text, {
        todo: other ? 'What is new still goes to the main folder.' : p.level === 'warn' ? 'Your other libraries carry on.' : '',
        acts: [check('all', 'Check again'), go('settings/files', 'Choose folders', 'ghost')]
      });
    },
    may_not_delete: function (p) {
      var kinds = cap(kindsOf(p) || 'files');
      var each = foldersOf(p);
      var paths = list(each) || 'the folder';
      return folder(p, kinds + ' can’t be replaced with better ones',
        'mediaman may add to ' + paths + ' but not delete from ' + (each.length > 1 ? 'them' : 'it') + ', so upgrades stop there.', {
          brief: 'mediaman may not delete from ' + paths + '.',
          todo: 'Add ' + paths + ' to MEDIAMAN_DELETE_ROOTS where mediaman is set up on your server, then restart it.',
          acts: [check('all', 'Check again')]
        });
    },
    not_moved_over: function (p) {
      return alone('Not everything came over', p.text,
        { brief: p.text, to: null, acts: [['put-away', 'Put it away', 'primary']] });
    }
  };

  function unknown(p) {
    return {
      title: p.name ? short(p.name) + ' needs a look' : 'Something needs a look',
      text: p.text || 'mediaman didn’t say what.',
      brief: p.text,
      acts: [check('all', 'Check again')]
    };
  }

  /* Whether a disk that has not answered may yet take what *p* says cannot be filed. */
  function mayAnswer(p, data) {
    return p.code === 'folder_slow' || (p.at === 'file' && (data.problems || []).some(function (q) {
      return q.code === 'folder_slow' || q.code === 'folder_checking';
    }));
  }

  /* The colour of *p* wherever it shows: red where nothing can be downloaded because of it,
     amber where something still works or it runs out later, grey for what is not set up yet or
     is no trouble. */
  function tone(p) {
    if (p.level === 'stop') return 'bad';
    return p.level === 'setup' || p.code === 'nzbget_second' ? 'off' : 'care';
  }

  /* The line above a lead's title. */
  function lead(p, data) {
    if (p.code === 'folder_checking') return ['care', data.gaveUp ? 'Needs a look' : 'Still checking'];
    if (p.code === 'nzbget_news_unproven') return ['care', 'Not sure yet'];
    if (p.level === 'setup') return ['go', 'Not ready yet'];
    if (p.level === 'warn') return ['care', 'Downloading works, but'];
    if (p.level !== 'stop') return ['care', 'Needs a look'];
    // A disk may yet answer, so it is not said that nothing can download.
    if (mayAnswer(p, data)) return ['bad', 'Needs a look'];
    if (p.code === 'indexer_used_up' || p.code === 'indexer_limited') {
      return ['bad', p.until ? 'Nothing new until ' + clock(p.until) : 'Nothing new for now'];
    }
    return ['bad', p.at === 'find' ? 'Nothing new can be found' : p.at === 'file' ? 'Nothing can be filed' : 'Nothing can download'];
  }

  /* Where a press on the problem's row leads. */
  function placeOf(p) {
    if (p.about === 'nzbget') return BASE + '/nzbget';
    if (p.about === 'indexer') return BASE + '/indexer-' + (p.id === null || p.id === undefined ? 'new' : p.id);
    return null;
  }

  function problem(p, data, opts) {
    var make = Object.prototype.hasOwnProperty.call(PROBLEMS, p.code) ? PROBLEMS[p.code] : unknown;
    var words = make(p, data, opts || {});
    return Object.assign({
      text: '', todo: '', brief: '', short: '', nav: words.title, form: null, acts: [], to: placeOf(p),
      tone: tone(p),
      lead: lead(p, data)
    }, words);
  }

  /* ── The rows ── */

  function problemsOf(data, about, id) {
    return (data.problems || []).filter(function (p) { return p.about === about && (id === undefined || p.id === id); });
  }

  /* A state with no words here shows the words of the problem that bears it. */
  function saidBy(data, state, about, id) {
    var p = problemsOf(data, about, id).filter(function (x) { return x.code === state; })[0];
    return p && p.text ? p.text : 'Needs a look';
  }

  function soon(days) { return typeof days === 'number' && days <= 30; }

  /* What is switched off by choice is grey, unless that stops everything: the problem *code*. */
  function offTone(data, code) {
    return (data.problems || []).some(function (p) { return p.code === code; }) ? 'bad' : 'off';
  }

  function indexerLine(row, data) {
    var state = row.state;
    if (!row.enabled || state === 'off') return [offTone(data, 'indexers_off'), 'Switched off'];
    if (state === 'unused') return [offTone(data, 'indexers_off'), 'Never used: searching and new releases are both off'];
    var p = problemsOf(data, 'indexer', row.id).filter(function (x) { return x.code === state; })[0] || {};
    var until = row.until || p.until;
    var its = tone(p);
    if (state === 'indexer_key') return [its, 'Refuses your key'];
    if (state === 'indexer_key_unreadable') return [its, 'Needs its key again'];
    if (state === 'indexer_address') {
      return p.what === 'refused' ? [its, 'mediaman may not connect to it', 'Blocked address']
        : [its, p.what === 'path' ? 'Nothing at this address' : 'No site at this address', 'Wrong address'];
    }
    if (state === 'indexer_never') return [its, 'Has never answered'];
    if (state === 'indexer_down') return [its, 'Not answering' + (until ? '. Next try at ' + clock(until) : '')];
    if (state === 'indexer_fault') return [its, 'Isn’t working'];
    // What keeps it from being asked is said before how long it is paid for.
    if (state === 'indexer_limited') return [its, 'At its limit' + (until ? ' until ' + clock(until) : ''), 'At its limit'];
    if (state === 'indexer_used_up') return [its, 'Used up for today' + (until ? ', goes on ' + at(until, data.now) : '')];
    if (soon(row.expires_in)) return ['care', ranOut(row.expires_in)];
    if (state === 'new' || (state === 'ok' && !row.searched_at)) return ['ok', 'Not searched yet'];
    if (state === 'ok' || state === 'indexer_expiring' || state === 'indexer_expired') {
      return ['ok', (row.searched_at ? 'Searched ' + ago(row.searched_at, data.now) : 'Not searched yet') +
        (row.expires_on ? '' : ' · no end date')];
    }
    return ['care', saidBy(data, state, 'indexer', row.id)];
  }

  function nzbgetLine(data) {
    var client = data.nzbget;
    var state = client.state;
    if (!client.enabled || state === 'off') return [offTone(data, 'nzbget_off'), 'Switched off'];
    if (data.checking) return ['', 'Checking…'];
    if (state === 'ok' || state === 'nzbget_second') return ['ok', host(client.url)];
    if (state === 'nzbget_renames') return ['care', 'Can lose episodes'];
    if (state === 'nzbget_down') {
      var down = problemsOf(data, 'nzbget').filter(function (p) { return p.code === state; })[0];
      return ['bad', 'Not answering' + (down && down.since ? ' since ' + since(down.since, data.now) : '')];
    }
    if (state === 'nzbget_news_unproven') return ['care', 'Not proven yet'];
    // What a tile has no room to say in full.
    var brief = { nzbget_news_server: 'News server fails', nzbget_address: 'Wrong address',
      nzbget_password_unreadable: 'Needs password' }[state];
    var words = {
      nzbget_never: 'Has never answered', nzbget_address: 'mediaman can’t reach this address',
      nzbget_login: 'Refuses the login', nzbget_paused: 'Paused',
      nzbget_password_unreadable: 'Needs its password again', nzbget_no_history: 'Keeps no history',
      nzbget_no_news: 'Has no news server yet',
      nzbget_news_server: 'Gets nothing from its news server'
    }[state];
    return ['bad', words || saidBy(data, state, 'nzbget'), brief];
  }

  function libraryLine(library, data) {
    var state = library.state;
    var where = (library.folder || '') + (library.more ? ' and ' + library.more + ' more' : '');
    if (state === 'no_folder') return ['off', 'No folder chosen yet'];
    if (state === 'with_tv') return ['off', 'Goes with TV'];
    if (state === 'unknown') return ['', where];
    if (state === 'ok') return ['ok', where];
    if (state === 'slow') return ['care', 'Copied from another disk, which is slower'];
    var known = {
      category_missing: 'NZBGet has no place for it',
      folder_unseen: 'mediaman can’t see NZBGet’s folder',
      not_writable: 'mediaman can’t write there',
      folder_missing: 'The folder can’t be found',
      library_away: 'Its folder can’t be reached',
      folder_slow: 'Its disk is slow to answer',
      folder_checking: data.gaveUp ? 'Its disk hasn’t answered' : 'Still being checked',
      may_not_delete: 'Upgrades can’t replace files there'
    }[state];
    var p = (data.problems || []).filter(function (x) {
      return x.code === state && (!(x.kinds || []).length || x.kinds.indexOf(library.kind) !== -1);
    })[0];
    if (p && p.what === 'other' && state === 'library_away') known = 'Another of its folders can’t be reached';
    if (p && p.asks) known = p.asks.unwritable ? 'Can’t write to it. Check its permissions.' : 'Empty. Say whether its disk is connected.';
    return [p ? tone(p) : 'care', known || (p && p.text ? p.text : 'Needs a look')];
  }

  /* ── A real download ── */

  /* "The Show, S1 E2" from what was found; before that, what was asked for. */
  function runName(run) {
    var found = run.found;
    if (!found) return run.title || '';
    var episode = found.season === null || found.season === undefined ? '' :
      ', S' + found.season + (found.episode === null || found.episode === undefined ? '' : ' E' + found.episode);
    return found.title + episode;
  }

  function failed(title, text, more) {
    return Object.assign({ tone: 'bad', lead: 'It didn’t work', title: title, text: text }, more);
  }

  var RUNS = {
    nothing_small: function (run) {
      return failed('Nothing small turned up',
        'That is no fault of your settings: your indexers answered, but had no “' + run.title +
        '” under 200 MB. Try a short episode of a well-known show.',
        { tone: 'care', lead: 'It didn’t get far', choose: true });
    },
    no_indexer_answered: function () {
      return failed('No indexer answered', 'mediaman couldn’t search, so nothing was fetched.');
    },
    not_handed_over: function () {
      return failed('The file didn’t reach NZBGet', 'mediaman found one but couldn’t hand it over.');
    },
    nzbget_unreachable: function () {
      return failed('NZBGet stopped answering', 'Check that it is running, then try again.', { open: true });
    },
    nzbget_refused: function () {
      return failed('NZBGet wouldn’t take it', 'NZBGet’s own messages say why.', { open: true });
    },
    news_server: function (run) {
      return failed('NZBGet got nothing from its news server',
        (run.tries > 1 ? 'mediaman tried ' + files(run.tries) + ' and not one part arrived'
          : 'Not one part of the file arrived') +
        ', so your indexers and folders are fine. The news server account in NZBGet has probably ended, or its login is wrong.',
        { more: 'Look in NZBGet under Settings, News-servers, and press Test there.', open: true });
    },
    bad_uploads: function (run) {
      return failed('The uploads were broken',
        (run.tries > 1 ? 'mediaman tried ' + files(run.tries) + ' and none was whole.' : 'The file was not whole.') +
        ' That happens with old posts. Try another title.', { choose: true });
    },
    disk_full: function () {
      return failed('The disk is full', 'There isn’t room for the test file. Free some space, then try again.');
    },
    not_moved: function () {
      return failed('NZBGet couldn’t move the finished file', 'NZBGet’s own messages say why.', { open: true });
    },
    not_seen: function () {
      return failed('mediaman couldn’t see the finished file',
        'NZBGet finished it, in a folder mediaman sees under another name or can’t open.');
    },
    not_writable: function () {
      return failed('mediaman couldn’t file it', 'It can’t write to the folder it has to file into.');
    },
    too_long: function () {
      return failed('It took too long', 'mediaman gives a real download 30 minutes, then stops.', { open: true });
    },
    left_behind: function () {
      return failed('The test files are still there', 'The step below says which. Delete them by hand.',
        { tone: 'care', lead: 'One thing was left' });
    },
    other: function () { return failed('The download didn’t finish', 'The step below says why.'); }
  };

  /* A run that has ended, or is under way. */
  function runWords(run) {
    if (run.running) {
      return { tone: '', lead: '', title: 'Trying a real download', text: 'You can leave this page. It carries on without you.' };
    }
    var broke = (run.steps || []).some(function (s) { return s.state === 'problem'; });
    var code = run.code || (broke ? 'other' : null);
    if (!code) {
      return { tone: '', lead: '', title: 'Your indexers, NZBGet and its news server all work',
        text: runName(run) + ' was found, downloaded and filed in a test folder.' +
          (run.seconds ? ' It took ' + duration(run.seconds) + '.' : ''), done: true };
    }
    return (Object.prototype.hasOwnProperty.call(RUNS, code) ? RUNS[code] : RUNS.other)(run);
  }

  /* ── Changing NZBGet's settings ── */

  // Why they were not changed, or what is left to do: title, text, and what can be pressed next.
  // `byHand` says that pressing again cannot help, so it is to be done in NZBGet.
  var REFUSALS = {
    nzbget_old: ['This NZBGet is too old for that',
      'NZBGet older than 25.4 can lose settings when another program saves them.', ['check', 'visit'], true],
    nzbget_refused: ['mediaman left NZBGet’s settings alone',
      'It could not save them back unchanged, so nothing was changed.', ['check', 'visit'], true],
    nzbget_login: ['This login may not change NZBGet’s settings',
      'NZBGet keeps that to its main login.', ['check', 'visit'], true],
    nzbget_adding: ['NZBGet’s settings are already being changed',
      'This takes a minute or so. The page shows how it went by itself.', []],
    nzbget_busy: ['NZBGet is downloading',
      'mediaman has to restart it for this. Try again when nothing is downloading or being unpacked.', ['again']],
    nzbget_paused: ['NZBGet is paused',
      'mediaman has to restart it for this, which would end the pause. Resume it, then try again.', ['resume', 'again']],
    nzbget_unloaded: ['NZBGet has settings it has not loaded',
      'Nothing was changed. Reload it in NZBGet, then try again, or do it by hand.', ['again', 'visit'], true],
    nzbget_start_options: ['NZBGet’s login is not the one in its settings file',
      'Most likely Docker gives NZBGet its login as it starts. mediaman leaves such a file alone, so nothing was changed.',
      ['check', 'visit'], true],
    nzbget_changed: ['Someone saved NZBGet’s settings just now',
      'mediaman left theirs as they are. Look at them in NZBGet, then try again.', ['again', 'visit']],
    // The server's words: whether it can still put them back, only it knows.
    nzbget_unsure: ['Check NZBGet’s settings before you restart it', '', ['again', 'visit'], false, 'bad'],
    nzbget_restart: ['Saved. NZBGet needs a restart',
      'Restart NZBGet when nothing is downloading, then check again.', ['check', 'visit']],
    nzbget_not_back: ['Saved, but NZBGet hasn’t come back',
      'Restart NZBGet, then check again.', ['check', 'visit'], false, 'bad'],
    nzbget_left_paused: ['Saved, but NZBGet is paused',
      'It stayed paused after its restart. Resume it; its settings may hold an error.', ['resume', 'visit']]
  };

  /* A refusal to change them. The server's words stand where a code is not known here, and
     where they say which setting is in the way. */
  function refusal(code, message) {
    var known = Object.prototype.hasOwnProperty.call(REFUSALS, code) ? REFUSALS[code]
      : ['That didn’t work', '', ['again']];
    // The page says how it is done by hand.
    var text = code === 'nzbget_refused' && message
      ? message.replace(/(, or|\.) do it by hand\.$/i, '.') : known[1];
    return { title: known[0], text: text || message || '', next: known[2], byHand: !!known[3], tone: known[4] || 'care' };
  }

  MM.settings.downloadingWords = {
    refusal: refusal,
    STOP_RENAMING: STOP_RENAMING,
    refusalCodes: Object.keys(REFUSALS),
    KINDS: KINDS,
    codes: Object.keys(PROBLEMS),
    runCodes: Object.keys(RUNS),
    problem: problem,
    tone: tone,
    indexerLine: indexerLine,
    nzbgetLine: nzbgetLine,
    libraryLine: libraryLine,
    run: runWords,
    runName: runName,
    host: host,
    date: date,
    clock: clock,
    ago: ago,
    dayOf: dayOf
  };
})();
