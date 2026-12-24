/**
 * setup/library.js — the library part: bring it over from another app, or read it from Plex.
 *
 * Either is a job on the server (ctx.job), so it runs on with the page closed: the part opens
 * at whatever the job, or else the saved state, says is true now.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var ui = MM.setup.ui;
  var esc = ui.esc, num = ui.num;

  var JOBS = '/api/setup/import';
  var ELSEWHERE_MS = 4000;
  var SHOWN = 5;
  /* What the library of each kind of app holds: an app is told of by what it brings. */
  var BRINGS = { radarr: 'films', sonarr: 'series' };
  var PHASES = { sync: 'Reading your Plex libraries', adopt: 'Adding titles from Plex' };
  var LOCAL = /^(https?:\/\/)?(localhost|127\.|\[::1\])/i;
  var LOCAL_HINT = 'Inside mediaman, localhost is mediaman itself unless it shares this machine’s network. Use the machine’s address, such as 192.168.1.20.';
  var RESTING = { arr: 'moved', reading: 'unread', plex: 'adopted', empty: 'empty' };
  /* What the password box says at each press: its own words are of saving credentials. */
  var BRING = { descText: 'Enter your password to bring your library over into mediaman. Your files aren’t moved.', confirmLabel: 'Confirm & bring over' };
  var READ = { descText: 'Enter your password to read your Plex library into mediaman. Your files stay as they are.', confirmLabel: 'Confirm & read' };

  /* What the form for an app holds, by its field, keys too: in this page's memory alone, until the
     library has come. */
  var typed = {};
  /* The row of the form each address sent was typed in. */
  var sentFrom = [];
  /* Where a folder of theirs was said to be here, by its app and its own path. */
  var typedFolders = {};
  /* Those of them the server was asked with. */
  var triedFolders = {};

  function plural(n, one, more) { return num(n) + ' ' + (n === 1 ? one : more); }

  function why(err, words) {
    if (err.error === 'reauth_cancelled') return 'Not started: this needs your password.';
    if (err.status === 429) return 'Too many tries in a row. Wait a minute, then try again.';
    return ui.say(err, words);
  }

  /* The server says "run it again": on this page that is another try, not a command. */
  function retold(words) {
    return String(words || '').replace(/\b([Rr])un (?:it )?again\b/g, function (m, r) { return (r === 'R' ? 'T' : 't') + 'ry again'; });
  }

  function reread(ctx) { return ctx.reload().catch(function () {}); }

  function resting(library) { return RESTING[library.state] || (library.open ? 'ask' : 'unread'); }

  function stageOf(ctx) {
    var job = ctx.job && ctx.job.job;
    /* A scan only reads folders for the libraries, which are Plex's part. */
    if (job && job.kind !== 'scan') {
      var arr = job.kind === 'arr';
      if (job.state === 'done') return arr ? 'moved' : 'adopted';
      if (job.state !== 'failed') return arr ? 'moving' : 'adopting';
      var code = job.error && job.error.code;
      if (code === 'missing_roots') return 'folders';
      if (code !== 'cancelled') return 'failed';
    }
    if (ctx.job && ctx.job.elsewhere) return 'elsewhere';
    return resting(ctx.state.library);
  }

  /* Draws another stage after a press: a button at work was disabled and lost the focus. */
  function move(body, stage, data, dir) {
    body.go(stage, data, dir);
    if (document.activeElement === document.body) body.focus();
  }

  /* ── Markup ── */

  var LINE = '<p class="fs-bad" role="alert" data-bad></p>';

  function say(form, words) { form.querySelector('[data-bad]').textContent = words; }

  function main(words, cls) {
    return '<button type="submit" class="btn btn--' + (cls || 'primary') + ' btn--lg">' + words + '</button>';
  }

  function other(words, attr, cls) {
    return '<button type="button" class="btn btn--' + (cls || 'ghost') + ' btn--lg" ' + attr + '>' + words + '</button>';
  }

  function counts(list) {
    var boxes = list.filter(function (c) { return c[0]; }).map(function (c) {
      return '<div><dd>' + num(c[0]) + '</dd><dt>' + (c[0] === 1 ? c[1] : c[2]) + '</dt></div>';
    });
    return boxes.length ? '<dl class="fs-count">' + boxes.join('') + '</dl>' : '';
  }

  function tmdbWarning(ctx, more) {
    return ctx.state.tmdb ? '' : ui.msg('Connect TMDB first', 'Without it, shows that TMDB has to identify are left behind.' + (more || ''), 'warn');
  }

  function progress(label) {
    return '<div class="fs-prog"><div class="fs-prog__t"><b data-what>' + label + '</b><span data-n></span></div>' +
      '<progress class="fs-bar" max="100" aria-label="' + label + '"></progress></div>';
  }

  function drawProgress(form, job) {
    var bar = form.querySelector('progress'), count = form.querySelector('[data-n]');
    var what = PHASES[job.phase] || String(job.phase || '').replace(/…$/, '');
    if (what) ui.text(form.querySelector('[data-what]'), what);
    if (job.total > 0) {
      var done = Math.min(job.done, job.total);
      bar.setAttribute('value', String(Math.round(done / job.total * 100)));
      count.textContent = num(done) + ' of ' + num(job.total) + (job.phase === 'adopt' ? ' libraries' : '');
    } else {
      bar.removeAttribute('value');
      count.textContent = '';
    }
  }

  /* Shows the job's progress while the stage is drawn, and goes on to what the job came to. */
  function watch(body, form) {
    var stage = body.stage;
    body.watch(function (ctx) {
      var next = stageOf(ctx);
      if (next === stage) { drawProgress(form, ctx.job.job); return; }
      /* Not from inside the stage's own drawing. */
      body.after(0, function () {
        var moving = stage === 'moving';
        var bad = moving && next === 'failed' && refusal(ctx.job.job.error);
        /* Kept where something stayed, as it may be brought over again. */
        if (moving && next === 'moved' && brought(ctx.job.job.summary) && !stayed(ctx.job.job.summary)) typed = {};
        if (bad) move(body, 'form', { bad: bad });
        else if (moving && next === 'moved' && allCame(ctx)) body.done(broughtOver(ctx));
        /* The job is gone and brought in no whole library: mediaman was started again. */
        else move(body, next, { cut: moving && !ctx.job.job && next !== 'moved' });
      });
    });
  }

  function brought(sum) { return !!(sum.movies || sum.series); }

  /* A move that left nothing to do. */
  function allCame(ctx) {
    var sum = ctx.job.job.summary, library = ctx.state.library;
    /* With one app of the two still to bring, the offer of it is something to read. */
    var oneLeft = library.open && brings(library).length === 1;
    return brought(sum) && !stayed(sum) && !unfound(library) && !library.unread && !oneLeft;
  }

  function filmsOrSeries(n) { return plural(n, 'film or series', 'films or series'); }

  /* Why `total` titles were left, as far as it was the same for every one; `otherwise` follows
     "take it/them". */
  function whyNot(total, why, otherwise) {
    var one = total === 1;
    if (why === 'match') return 'mediaman couldn’t match ' + (one ? 'it' : 'them') + ' in TMDB';
    if (why === 'no_tmdb') return 'TMDB isn’t connected, and mediaman needs it to know what ' + (one ? 'it is' : 'they are');
    if (why === 'tmdb_away') return 'mediaman couldn’t look ' + (one ? 'it' : 'them') + ' up in TMDB this time';
    if (why === 'files') return 'mediaman couldn’t find or use ' + (one ? 'its' : 'their') + ' files';
    return 'mediaman couldn’t take ' + (one ? 'it' : 'them') + ' ' + otherwise;
  }

  /* What a reading of Plex left out. */
  function leftOut(sum) {
    var total = sum.skipped_total, libraries = sum.skipped_libraries, said = [];
    if (total) said.push(filmsOrSeries(total) + ' couldn’t be taken in: ' + whyNot(total, sum.skipped_why, 'in as Plex has ' + (total === 1 ? 'it' : 'them')) + '.');
    if (libraries) said.push(plural(libraries, 'Plex library', 'Plex libraries') + ' couldn’t be taken in: mediaman couldn’t find ' + (libraries === 1 ? 'it or its' : 'them or their') + ' files.');
    return said.join(' ');
  }

  /* What stayed behind, in one line; empty where everything came. */
  function stayed(sum) {
    var said = [], n = sum.skipped_total;
    if (n) said.push(filmsOrSeries(n) + ' couldn’t be brought in: ' + whyNot(n, sum.skipped_why, 'over from your other app') + '.');
    if (sum.partial_total) said.push(filmsOrSeries(sum.partial_total) + ' didn’t come over completely.');
    return said.join(' ');
  }

  /* Says only what this move brought: an earlier one may have left titles behind. */
  function came(sum) {
    return 'Your ' + (sum.movies && sum.series ? 'films and series' : sum.movies ? 'films' : 'series') + ' are in mediaman';
  }

  function switchOff(sum) {
    return 'You can switch off the ' + (sum.movies && sum.series ? 'apps' : 'app') + ' they came from.';
  }

  /* What a move is told with where it goes on by itself. */
  function broughtOver(ctx) {
    var sum = ctx.job.job.summary;
    return came(sum) + (sum.wanted ? ', and ' + plural(sum.wanted, 'title is', 'titles are') + ' still wanted' : '') +
      '. ' + switchOff(sum);
  }

  /* The way on from what the library came to, on the setup page: it opens the next part. */
  function onward(ctx, somethingElse) {
    if (ctx.place !== 'setup') return '';
    return other('Continue', 'data-continue', somethingElse ? 'ghost' : 'primary');
  }

  function wireOnward(body, form) {
    var btn = form.querySelector('[data-continue]');
    if (btn) btn.addEventListener('click', function () { body.done(); });
  }

  /* The field a failed check is about, where the server says which of those typed it was. */
  function refusal(error) {
    if (error.at === undefined) return null;
    var row = sentFrom[error.at] === undefined ? error.at : sentFrom[error.at];
    var local = error.field === 'url' && LOCAL.test(typed['url' + row]) && /^Nothing answered/.test(error.message);
    return { field: error.field + row, why: local ? LOCAL_HINT : error.message };
  }

  /* ── What a press starts ── */

  /* A button or a choice at work. Returns what puts it back. */
  function working(btn, words) {
    if (!btn.classList.contains('fs-pick')) return ui.busy(btn, words);
    var back = ui.keeper(btn);
    var chevron = btn.querySelector('.fs-pick__c');
    var spinner = MM.dom.el('span', 'btn-spinner fs-pick__c', null, { 'aria-hidden': 'true' });
    var picks = btn.parentNode.querySelectorAll('.fs-pick');
    var were = Array.prototype.map.call(picks, function (p) { return p.disabled; });
    picks.forEach(function (p) { p.disabled = true; });
    chevron.replaceWith(spinner);
    return function () {
      picks.forEach(function (p, i) { p.disabled = were[i]; });
      spinner.replaceWith(chevron);
      back();
    };
  }

  /* Sends a press, which may ask for the password first. o: {url, body, words, ask, then, refused} */
  function send(body, form, btn, o) {
    var live = body.live(), undo = working(btn, o.words);
    say(form, '');
    MM.reauth.run(function () { return MM.api.post(o.url, o.body); }, o.ask).then(function () {
      return reread(body.ctx).then(function () { if (live()) o.then(); });
    }, function (err) {
      if (!live()) return;
      undo();
      if (o.refused && o.refused(err)) return;
      if (err.error !== 'busy') { say(form, why(err, 'That didn’t work. Try again.')); return; }
      reread(body.ctx).then(function () {
        if (!live()) return;
        if (body.ctx.job && body.ctx.job.elsewhere) move(body, 'elsewhere');
        else say(form, why(err, 'An import is already running. Wait for it to finish.'));
      });
    });
  }

  /* Whether another reading of Plex may find more. */
  function unfound(library) { return library.unfound > 0; }

  /* Towards a move: the form for an app's address and key. */
  function bring(body) { move(body, 'form', {}, 1); }

  /* An import that ended before all had come: by a restart of mediaman, or stopped. */
  function cutShort(body) {
    var now = body.ctx.job || {}, last = now.last || {}, error = now.job && now.job.error;
    var cut = body.data.cut || last.cut_short;
    if (!cut && !last.stopped && !(error && error.begun)) return '';
    return ui.msg(cut ? 'mediaman was restarted during the import' : 'The import was stopped', 'What came is kept. Bring it over again for the rest.', 'warn');
  }

  /* Reads the Plex libraries in. `shut` closes the row, as the reading needs nobody. */
  function read(body, form, btn, shut) {
    send(body, form, btn, {
      url: JOBS + '/plex', body: {}, words: 'Starting…', ask: READ,
      then: function () { if (shut) body.done(); else move(body, 'adopting'); },
    });
  }

  /* Asks the job to stop; what it has brought in stays. */
  function cancel(body, form, btn, then) {
    var live = body.live(), undo = ui.busy(btn, 'Stopping…');
    say(form, '');
    MM.api.post(JOBS + '/' + encodeURIComponent(body.ctx.job.job.id) + '/cancel').then(function () {
      if (live() && then) then();
    }, function (err) {
      if (!live()) return;
      /* Gone already, so there is nothing left to stop. */
      if (err.status === 404) { reread(body.ctx); if (then) then(); return; }
      undo();
      say(form, why(err, 'It couldn’t be stopped. Try again.'));
    });
  }

  function wireBring(body, form) {
    form.querySelectorAll('[data-bring]').forEach(function (btn) {
      btn.addEventListener('click', function () { bring(body); });
    });
  }

  /* ── The offer, and the two apps ── */

  function choice(attr, tile, words, sub, off) {
    return '<button type="button" class="fs-pick" ' + attr + (off ? ' disabled' : '') + '>' + tile + '<span class="fs-pick__t">' + words +
      '<small>' + sub + '</small></span>' + ui.icon('i-chevron-right', 'fs-pick__c') + '</button>';
  }

  var PLEX_FIRST = {
    none: 'Connect Plex first',
    no_libraries: 'Choose your Plex libraries first',
    no_folders: 'Give your Plex libraries their folders first',
  };

  function ask(body) {
    var plex = body.ctx.state.plex.state;
    return {
      lead: 'mediaman can take over the films and series another app looks after: what you have, what you’re still waiting for, and your quality choices.',
      html: cutShort(body) + '<div class="fs-list">' +
        choice('data-bring data-first', ui.tile('library'), 'Bring your library from another app',
          'It takes one address and one key. Your files aren’t moved') +
        choice('data-read', ui.tile('plex'), 'I don’t have one', PLEX_FIRST[plex] || 'mediaman learns what you have from Plex', plex !== 'ok') +
        '</div>' + LINE,
      wire: function (form) {
        wireBring(body, form);
        var no = form.querySelector('[data-read]');
        no.addEventListener('click', function () { read(body, form, no, true); });
      },
    };
  }

  function appFields(row, d, shown) {
    function bad(field) { return d.bad && d.bad.field === field ? d.bad.why : ''; }
    return '<div class="fs-app" role="group" aria-label="' + (row ? 'Second app' : 'App') + '" data-app="' + row + '"' + (shown ? '' : ' hidden') + '>' +
      (row ? '<b class="fs-app__h">Second app</b>' : '') +
      ui.field({ name: 'url' + row, label: 'Address', placeholder: 'http://192.168.1.20:8000', inputmode: 'url', error: bad('url' + row) }) +
      ui.field({ name: 'key' + row, label: 'API key', type: 'password', error: bad('key' + row) }) +
      '</div>';
  }

  function connect(body, form, btn) {
    var given = [];
    [0, 1].forEach(function (row) {
      var url = ui.val(form, 'url' + row), secret = ui.val(form, 'key' + row);
      if (url || secret) given.push({ row: row, url: url, secret: secret });
    });
    if (!given.length) { ui.refuse(form, 'url0', 'Enter the address.'); return; }
    for (var i = 0; i < given.length; i++) {
      var g = given[i];
      if (!g.url) { ui.refuse(form, 'url' + g.row, 'Enter the address.'); return; }
      if (!g.secret) { ui.refuse(form, 'key' + g.row, 'Enter its API key.'); return; }
    }
    sentFrom = given.map(function (g) { return g.row; });
    var apps = given.map(function (g) {
      return { url: /^[a-z][a-z0-9+.-]*:\/\//i.test(g.url) ? g.url : 'http://' + g.url, key: g.secret };
    });
    send(body, form, btn, {
      url: JOBS + '/app', body: { apps: apps }, words: 'Connecting…', ask: BRING,
      then: function () { typedFolders = {}; triedFolders = {}; move(body, 'moving', {}, 1); },
      refused: function (err) {
        if (err.error !== 'bad_url' || !err.data || !given[err.data.at]) return false;
        ui.refuse(form, 'url' + given[err.data.at].row, ui.say(err, 'mediaman can’t use that address.'));
        return true;
      },
    });
  }

  function form(body, d) {
    var second = !!(typed.url1 || typed.key1) || !!(d.bad && /1$/.test(d.bad.field));
    return {
      lead: 'mediaman only reads from it. Its key is in that app, under Settings, General.',
      html: '<div class="fs-apps">' + appFields(0, d, true) + appFields(1, d, second) +
        '<button type="button" class="btn btn--ghost fs-add" data-add' + (second ? ' hidden' : '') + '>Add another app</button></div>' +
        tmdbWarning(body.ctx) + LINE,
      acts: main('Bring it over') + other('Back', 'data-go="' + resting(body.ctx.state.library) + '" data-dir="-1"'),
      wire: function (el) {
        el.querySelectorAll('.inp').forEach(function (input) {
          var name = input.getAttribute('name'), hint = /^url/.test(name) && el.querySelector('[data-field="' + name + '"] .fs-help');
          input.value = typed[name] || '';
          input.addEventListener('input', function () {
            typed[name] = input.value;
            if (!hint) return;
            hint.setAttribute('data-help', LOCAL.test(input.value.trim()) ? LOCAL_HINT : '');
            hint.textContent = hint.getAttribute('data-help');
          });
        });
        var add = el.querySelector('[data-add]');
        add.addEventListener('click', function () {
          el.querySelector('[data-app="1"]').hidden = false;
          add.hidden = true;
          el.querySelector('[name="url1"]').focus();
        });
        if (d.said) say(el, d.said);
        /* To the field that was refused, rather than the first empty one. */
        if (d.bad) body.after(0, function () { el.querySelector('[name="' + d.bad.field + '"]').focus(); });
      },
      submit: function (el, btn) { connect(body, el, btn); },
    };
  }

  /* Tries the move again on the keys the job still holds, with the folders typed. */
  function again(body, el, btn, places) {
    send(body, el, btn, {
      url: JOBS + '/' + encodeURIComponent(body.ctx.job.job.id) + '/map', body: { folders: places }, words: 'Looking…', ask: BRING,
      then: function () { move(body, 'moving'); },
      refused: function (err) {
        if (err.status !== 404) return false;
        move(body, 'form', { said: 'That took more than 30 minutes, so it has to start again. Nothing is lost.' });
        return true;
      },
    });
  }

  /* Folders of theirs that fit none of mediaman's own. */
  function folders(body) {
    var lost = body.ctx.job.job.error.folders, one = lost.length === 1;
    var apps = lost.some(function (f) { return f.app !== lost[0].app; }) ? 'apps' : 'app';
    /* Two apps may give two folders one name. */
    var keys = lost.map(function (f) { return f.app + ' ' + f.path; });
    function example(f) { return f.app === 'radarr' ? '/media/films' : '/media/tv'; }
    return {
      lead: 'mediaman can’t tell where ' + (one ? 'this folder of your other app is' : 'these folders of your other ' + apps + ' are') +
        ' here. If the disk is away, connect it and look again. If not, type where ' + (one ? 'it is.' : 'each is.'),
      html: '<div class="fs-list">' + lost.map(function (f, i) {
        var said = typedFolders[keys[i]];
        return '<div class="fs-line">' + ui.mark('bad') + '<span class="fs-line__t"><code>' + esc(f.path) + '</code>' +
          (BRINGS[f.app] ? '<small>Your ' + BRINGS[f.app] + '</small>' : '') + '</span></div>' +
          '<div class="fs-line fs-line--f">' + ui.field({
            name: 'map' + i, label: 'Where is it here?', value: said, placeholder: example(f), mono: true,
            help: 'The same folder, as set where mediaman runs.', error: said && said === triedFolders[keys[i]] ? 'Its files aren’t there, or it’s another library’s folder.' : '',
          }) + '</div>';
      }).join('') + '</div>' + LINE,
      acts: main('Look again') + other('Not now', 'data-drop'),
      wire: function (el) {
        /* Kept as it is typed, so that opening another row does not lose it. */
        keys.forEach(function (key, i) {
          el.querySelector('[name="map' + i + '"]').addEventListener('input', function (e) { typedFolders[key] = e.target.value.trim(); });
        });
        var drop = el.querySelector('[data-drop]');
        drop.addEventListener('click', function () {
          cancel(body, el, drop, function () { move(body, resting(body.ctx.state.library), {}, -1); });
        });
      },
      submit: function (el, btn) {
        var given = [];
        for (var i = 0; i < lost.length; i++) {
          var here = typedFolders[keys[i]];
          if (!here) continue;
          if (here.charAt(0) !== '/') {
            ui.refuse(el, 'map' + i, 'Start it with a slash, such as ' + example(lost[i]) + '.');
            return;
          }
          given.push({ path: lost[i].path, app: lost[i].app, here: here });
        }
        keys.forEach(function (key) { triedFolders[key] = typedFolders[key]; });
        again(body, el, btn, given);
      },
    };
  }

  /* A move or a reading at work: its progress, and a way to stop it. */
  function atWork(body, lead, label) {
    return {
      lead: lead,
      html: progress(label) + LINE,
      acts: other('Stop', 'data-stop'),
      wire: function (el) {
        var stop = el.querySelector('[data-stop]');
        stop.addEventListener('click', function () {
          /* A move that has brought nothing yet is not waited for: its app may be what hangs.
             Any other goes when the job has stopped, which the watcher sees. */
          var job = body.ctx.job.job, idle = job.kind === 'arr' && job.state === 'running';
          cancel(body, el, stop, idle && function () { move(body, 'form', {}, -1); });
        });
        watch(body, el);
      },
    };
  }

  function moving(body) {
    return atWork(body, 'You can carry on. This keeps going even if you close the page, though not through a restart of mediaman.', 'Connecting');
  }

  function adopting(body) {
    return atWork(body, 'Your files stay as they are. mediaman only learns what you have, so it’s never downloaded twice.', 'Reading your library from Plex');
  }

  /* ── What it came to ── */

  /* A reading leaves a file out where it is not at the path Plex gives for it. */
  function notFound(library) {
    if (!unfound(library)) return '';
    return ui.msg(plural(library.unfound, 'file wasn’t', 'files weren’t') + ' found',
      'Check that the disk they’re on is there, and that Plex and mediaman see the same folders. Then read your library again.', 'warn');
  }

  /* A library switched on since the last reading, and what reading it does. */
  function notRead(library) {
    return library.unread ? ui.msg('A library you switched on hasn’t been read',
      'Reading it changes nothing in your files, and only new episodes are fetched from then on.', 'warn') : '';
  }

  function brings(library) {
    return library.apps.filter(function (a) { return BRINGS[a]; }).map(function (a) { return BRINGS[a]; });
  }

  /* What one app alone did not bring, while a move may still start. */
  function theOtherApp(library) {
    var has = brings(library);
    if (!library.open || has.length !== 1) return '';
    return other('Bring in your ' + (has[0] === 'films' ? 'series' : 'films') + ' too', 'data-bring', 'secondary');
  }

  function moved(body) {
    var state = body.ctx.state, library = state.library, job = body.ctx.job && body.ctx.job.job;
    var sum = job && job.kind === 'arr' && job.state === 'done' && job.summary;
    var last = body.ctx.job && body.ctx.job.last, cut = library.open ? cutShort(body) : '', none = sum && !brought(sum);
    var left = stayed(sum || (last && last.moved) || {});
    var again = library.open && !none && (cut || left) ? other('Bring it over again', 'data-bring', cut ? 'primary' : 'secondary') : '';
    var view = {
      acts: (unfound(library) ? main('Read it again') : library.unread ? main('Read it from Plex') : '') +
        (none && library.open ? other('Try another address', 'data-bring', unfound(library) || library.unread ? 'secondary' : 'primary') : '') +
        (cut ? again : '') + onward(body.ctx, unfound(library) || library.unread || none || cut) + (cut ? '' : again) + theOtherApp(library),
      wire: function (el) { wireBring(body, el); wireOnward(body, el); },
      submit: function (el, btn) { read(body, el, btn); },
    };
    if (!sum) {
      view.lead = ('mediaman has what your import brought. ' + left).trim();
      view.html = cut + notRead(library) + LINE;
      return view;
    }
    var connected = !state.progress.missing.some(function (m) { return m === 'client' || m === 'indexer'; });
    var wanted = !sum.wanted ? '' : plural(sum.wanted, 'title is', 'titles are') + ' still wanted. ' +
      (state.mode === 'off' ? 'Downloading is switched off, so mediaman doesn’t look for them yet. '
        : 'mediaman looks for ' + (sum.wanted === 1 ? 'it' : 'them') + ' once downloads are ' + (connected ? 'running' : 'connected') + '. ');
    view.title = none ? 'Nothing came over' : 'Brought in';
    view.lead = left ? (left + ' ' + wanted).trim()
      : none ? 'There was nothing to bring in.' : came(sum) + '. ' + wanted + switchOff(sum);
    view.html = counts([[sum.movies, 'film', 'films'], [sum.series, 'show', 'shows']]) + notRead(library) + LINE;
    return view;
  }

  function readWarning(ctx) {
    return tmdbWarning(ctx, ' Read your library again once it’s connected.');
  }

  function adopted(body) {
    var state = body.ctx.state, library = state.library, job = body.ctx.job && body.ctx.job.job;
    var sum = (job && job.kind === 'plex' && job.state === 'done' && job.summary) ||
      (body.ctx.job && body.ctx.job.last && body.ctx.job.last.read) || {};
    /* A reading that TMDB was missing from is still owed. */
    var owed = library.state === 'reading';
    var knows = [[sum.movies, 'film', 'films'], [sum.series, 'show', 'shows']].filter(function (c) { return c[0]; })
      .map(function (c) { return plural(c[0], c[1], c[2]); }).join(' and ');
    var gaps = [leftOut(sum), sum.owed_total ? 'Not everything could be read yet.' : ''].filter(Boolean);
    var nothing = library.state === 'plex' && library.held === false;
    /* Files it lists and mediaman cannot find are one thing, a Plex with nothing in it another. */
    var amiss = nothing && unfound(library);
    var lead;
    if (gaps.length) {
      /* Only what was taken in can be said not to be fetched again. */
      lead = [knows && 'mediaman knows your ' + knows + '.', gaps.join(' '), knows && 'Nothing it took in is fetched again.',
        sum.series && 'New episodes of the shows it took in come by themselves.'].filter(Boolean).join(' ');
    } else {
      lead = amiss ? 'mediaman found none of the films or shows Plex lists.'
        : nothing ? 'Your Plex library is empty for now.'
        : (knows ? 'mediaman knows your ' + knows + '.' : 'mediaman has read your Plex library.') +
          ' Nothing you have is fetched again. New episodes come by themselves.';
    }
    return {
      lead: lead,
      html: (owed ? notFound(library) + readWarning(body.ctx) : '') +
        (amiss && !gaps.length ? ui.msg('What to check', 'That the disk they’re on is there, and that Plex and mediaman see the same folders.', 'warn') : '') + notRead(library) + LINE,
      acts: (owed || unfound(library) ? main('Read it again') : library.unread ? main('Read it from Plex') : '') +
        onward(body.ctx, owed || unfound(library) || library.unread) + (nothing && !amiss && !owed && !library.unread ? main('Read it again', 'ghost') : '') +
        (library.open ? other('Bring over from another app', 'data-bring', 'secondary') : ''),
      wire: function (el) { wireBring(body, el); wireOnward(body, el); },
      submit: function (el, btn) { read(body, el, btn); },
    };
  }

  /* Plex's library has not been read, or nothing was to be brought in. */
  function unreadView(body, lead, may) {
    return {
      lead: lead,
      html: (may ? tmdbWarning(body.ctx) : '') + LINE,
      acts: (may ? main('Read it from Plex') : '') +
        (body.ctx.state.library.open ? other('Bring over from another app', 'data-bring', 'secondary') : ''),
      wire: function (el) { wireBring(body, el); },
      submit: function (el, btn) { read(body, el, btn); },
    };
  }

  function unread(body) {
    var library = body.ctx.state.library;
    /* Still owed may mean that part of it is in. */
    var owed = library.state === 'reading', all = owed ? 'all of ' : '';
    var view = unreadView(body, 'mediaman hasn’t read ' + all + 'your Plex library yet. Reading it changes nothing in your files, and nothing you have is fetched again.', true);
    if (owed) view.html = notFound(library) + view.html;
    return view;
  }

  function empty(body) {
    /* Once setup has finished, "bring nothing in" stands. */
    return unreadView(body, 'Nothing brought in.', !body.ctx.state.finished);
  }

  function failed(body) {
    var job = body.ctx.job.job, library = body.ctx.state.library, arr = job.kind === 'arr';
    var may = !arr || library.open;
    var silent = /^The (series|films) app\b.*(could not be reached|did not answer)/.exec(job.error.message);
    var kept = /\s*What was adopted before this is kept.*$/;
    /* The server's closing sentence about what is kept is said here. */
    var part = kept.test(job.error.message);
    var said = retold(job.error.message.replace(kept, ''));
    if (part) said += ' What came in stays.' + (may ? ' Try again to add the rest.' : '');
    return {
      html: ui.msg(silent ? 'Your ' + silent[1] + ' app stopped answering' : part ? 'It stopped partway' : 'That didn’t work', esc(said)) + LINE,
      /* A move whose keys are not held is tried again from the form. */
      acts: may ? main('Try again') + (arr && job.held ? other('Change the addresses', 'data-go="form" data-dir="1"') : '') : '',
      submit: function (el, btn) {
        if (job.held) again(body, el, btn, []);
        else if (arr) bring(body, el, btn);
        else read(body, el, btn);
      },
    };
  }

  function elsewhere(body) {
    var kind = body.ctx.job && body.ctx.job.elsewhere && body.ctx.job.elsewhere.kind;
    return {
      html: ui.msg(kind === 'plex' ? 'Another sign-in is reading the library from Plex' : 'Another sign-in is bringing a library in',
        'It carries on by itself. This page notices when it’s done.', 'now'),
      wire: function () {
        var live = body.live();
        function again() {
          body.after(ELSEWHERE_MS, function () {
            if (document.hidden) { again(); return; }
            MM.api.get(JOBS).then(function (answer) {
              if (!live()) return;
              if (answer.elsewhere) { again(); return; }
              reread(body.ctx).then(function () { if (live()) move(body, stageOf(body.ctx)); });
            }, function () { if (live()) again(); });
          });
        }
        again();
      },
    };
  }

  MM.setup.part('library', {
    start: stageOf,
    stages: {
      ask: ask, form: form, folders: folders, moving: moving, moved: moved,
      adopting: adopting, adopted: adopted, unread: unread, empty: empty, failed: failed, elsewhere: elsewhere,
    },
  });
})();
