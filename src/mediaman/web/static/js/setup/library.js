/**
 * setup/library.js — the library part: bring it over from Sonarr and Radarr, or read it from Plex.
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
  var APPS = { radarr: { name: 'Radarr', port: 7878 }, sonarr: { name: 'Sonarr', port: 8989 } };
  var PHASES = { sync: 'Reading your Plex libraries', adopt: 'Adding titles from Plex' };
  var LOCAL = /^(https?:\/\/)?(localhost|127\.|\[::1\])/i;
  var LOCAL_HINT = 'Inside mediaman, localhost is mediaman itself unless it shares this machine’s network. Use the machine’s address, such as 192.168.1.20.';
  var RESTING = { partly: 'stopped', arr: 'moved', reading: 'unread', plex: 'adopted', empty: 'empty' };
  /* What the password box says at each press: its own words are of saving credentials. */
  var LOOK = { descText: 'Enter your password to look at what Sonarr and Radarr hold. Nothing changes yet.', confirmLabel: 'Confirm' };
  var BRING = { descText: 'Enter your password to bring your library over into mediaman. Your files aren’t moved.', confirmLabel: 'Confirm & bring over' };
  var READ = { descText: 'Enter your password to read your Plex library into mediaman. Your files stay as they are.', confirmLabel: 'Confirm & read' };

  /* The addresses sent, to fill the fields with again. A key is not kept once the server has it. */
  var addresses = { radarr: '', sonarr: '' };
  /* Whether the last check used the addresses and keys the server has saved. */
  var usedSaved = false;
  /* The folders typed for theirs that were not found, by the path each was asked about. */
  var typedFolders = {};

  function plural(n, one, more) { return num(n) + ' ' + (n === 1 ? one : more); }

  function why(err, words) {
    if (err.error === 'reauth_cancelled') return 'Not started: this needs your password.';
    if (err.status === 429) return 'Too many tries in a row. Wait a minute, then try again.';
    return ui.say(err, words);
  }

  /* The command line shares the server's words: its "run it again" is a press here. */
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
      if (job.state === 'running') return arr ? 'checking' : 'adopting';
      if (job.state === 'ready') return 'ready';
      if (job.state === 'applying') return 'moving';
      if (job.state === 'done') return arr ? 'moved' : 'adopted';
      var code = job.error && job.error.code;
      if (code === 'expired') return 'expired';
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

  function main(words, off) {
    return '<button type="submit" class="btn btn--primary btn--lg"' + (off ? ' disabled' : '') + '>' + words + '</button>';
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

  /* The titles a count is of, each with the server's reason. A long list shows its first few. */
  function lines(total, list) {
    list = list || [];
    var rest = total - list.length;
    var all = list.map(function (t) { return '<div class="fs-left"><b>' + esc(t.title) + '</b>' + esc(t.reason) + '</div>'; });
    if (rest > 0) all.push('<div class="fs-left">and ' + num(rest) + ' more</div>');
    /* Never a button that shows only one more line. */
    if (all.length <= SHOWN + 1) return all.join('');
    return '<div>' + all.slice(0, SHOWN).join('') + '<div data-rest tabindex="-1" hidden>' + all.slice(SHOWN).join('') + '</div>' +
      '<button type="button" class="btn btn--ghost fs-all" data-all>Show all</button></div>';
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('[data-all]');
    if (!btn) return;
    var rest = btn.parentNode.querySelector('[data-rest]');
    rest.hidden = false;
    btn.remove();
    /* The pressed button is gone: the focus goes to what it showed. */
    rest.focus({ preventScroll: true });
  });

  /* A line that opens onto the titles it counts. */
  function titles(total, one, more, list) {
    if (!total) return '';
    return '<details class="fold-more"><summary>' + plural(total, one, more) + ui.icon('i-chevron-down') + '</summary>' +
      lines(total, list) + '</details>';
  }

  function notes(sum) {
    var list = sum.notes || [];
    if (!list.length) return '';
    var total = sum.notes_total || list.length, rest = total - list.length;
    return '<details class="fold-more"><summary>' + plural(total, 'note', 'notes') + ' from the move' + ui.icon('i-chevron-down') + '</summary>' +
      list.map(function (n) { return '<div class="fs-left">' + esc(retold(n)) + '</div>'; }).join('') +
      (rest > 0 ? '<div class="fs-left">and ' + num(rest) + ' more</div>' : '') + '</details>';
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
        var bad = stage === 'checking' && next === 'failed' && !usedSaved && refusal(ctx.job.job.error);
        if (bad) move(body, 'form', { bad: bad, dropped: true });
        else if (stage === 'moving' && next === 'moved' && allCame(ctx)) body.done(broughtOver(ctx));
        else move(body, next);
      });
    });
  }

  /* A move that left nothing to read about or to do. */
  function allCame(ctx) {
    var sum = ctx.job.job.summary, library = ctx.state.library;
    /* With one app of the two still to bring, the offer of it is something to read. */
    var oneLeft = library.open && appNames(library).length === 1;
    return !!sum && !sum.skipped_total && !sum.partial_total && !(sum.notes || []).length &&
      !more(library) && !unfound(library) && !library.unread && !oneLeft;
  }

  /* What a move is told with where it goes on by itself. */
  function broughtOver(ctx) {
    var library = ctx.state.library, sum = ctx.job.job.summary;
    return plural(library.came || sum.movies + sum.series, 'title', 'titles') + ' came over' +
      (sum.wanted ? ' and ' + plural(sum.wanted, 'is', 'are') + ' still wanted' : '') +
      '. You can stop ' + (appNames(library).join(' and ') || 'Sonarr and Radarr') + ' now.';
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

  /* The field a failed check is about, where the server's words name the app. */
  function refusal(error) {
    var app = /^(Sonarr|Radarr)\b/.exec(error.message || '');
    if (!app || (error.code !== 'unreachable' && error.code !== 'bad_url')) return null;
    var key = app[1].toLowerCase();
    if (/refused the API key/.test(error.message)) return { field: key + 'K', why: app[1] + ' refused this key. Copy it again.' };
    var local = LOCAL.test(addresses[key]) && /could not be reached|did not answer/.test(error.message);
    return { field: key + 'A', why: local ? LOCAL_HINT : retold(error.message) };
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
      if (o.taken) o.taken();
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

  /* Whether another run of the move may bring more, or another reading of Plex. */
  function more(library) { return (library.more || []).length > 0; }
  function unfound(library) { return library.unfound > 0; }

  function savedApps(ctx) {
    var old = ctx.state.old;
    return !!old && (old.state === 'in' || more(ctx.state.library));
  }

  /* Towards a move: a check with the saved addresses and keys, else the form to type them. */
  function bring(body, form, btn) {
    if (!savedApps(body.ctx)) { move(body, 'form', {}, 1); return; }
    send(body, form, btn, {
      url: JOBS + '/arr/dry-run', body: { saved: true }, words: 'Connecting…', ask: LOOK,
      then: function () { usedSaved = true; typedFolders = {}; move(body, 'checking', {}, 1); },
      refused: function (err) {
        if (err.error !== 'none_saved') return false;
        move(body, 'form', { said: ui.say(err, '') }, 1);
        return true;
      },
    });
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
    var btn = form.querySelector('[data-bring]');
    if (btn) btn.addEventListener('click', function () { bring(body, form, btn); });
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
      lead: 'mediaman does the work of both. It can take over your films and shows, what you’re still waiting for, and your quality choices.',
      html: '<div class="fs-list">' +
        choice('data-bring data-first', ui.tile('pair'), 'Yes, bring it all over',
          savedApps(body.ctx) ? 'Their addresses and keys are saved. You see what would come first' : 'You see what would come before anything changes') +
        choice('data-read', ui.tile('plex'), 'No, I don’t use them', PLEX_FIRST[plex] || 'mediaman learns what you have from Plex', plex !== 'ok') +
        '</div>' + LINE,
      wire: function (form) {
        wireBring(body, form);
        var no = form.querySelector('[data-read]');
        no.addEventListener('click', function () { read(body, form, no, true); });
      },
    };
  }

  function appFields(key, d) {
    var app = APPS[key];
    function bad(field) { return d.bad && d.bad.field === field ? d.bad.why : ''; }
    return '<div class="fs-app" role="group" aria-label="' + app.name + '"><b class="fs-app__h">' + ui.tile(key) + app.name + '</b>' +
      ui.field({ name: key + 'A', label: 'Address', value: addresses[key], placeholder: 'http://192.168.1.20:' + app.port, inputmode: 'url', error: bad(key + 'A') }) +
      ui.field({ name: key + 'K', label: 'API key', type: 'password', help: d.dropped && addresses[key] ? 'Type it again: mediaman doesn’t keep keys.' : '', error: bad(key + 'K') }) +
      '</div>';
  }

  function connect(body, form, btn, forget) {
    var given = [], typed = {};
    ['radarr', 'sonarr'].forEach(function (key) {
      var url = ui.val(form, key + 'A'), secret = ui.val(form, key + 'K');
      addresses[key] = url;
      if (url || secret) given.push({ key: key, url: url, secret: secret });
    });
    if (!given.length) { ui.refuse(form, 'radarrA', 'Enter at least one address.'); return; }
    for (var i = 0; i < given.length; i++) {
      var g = given[i];
      if (!g.url) { ui.refuse(form, g.key + 'A', 'Enter the address of ' + APPS[g.key].name + '.'); return; }
      if (!g.secret) { ui.refuse(form, g.key + 'K', 'Enter its API key.'); return; }
      typed[g.key] = { url: /^[a-z][a-z0-9+.-]*:\/\//i.test(g.url) ? g.url : 'http://' + g.url, key: g.secret };
    }
    send(body, form, btn, {
      url: JOBS + '/arr/dry-run', body: typed, words: 'Connecting…', ask: LOOK,
      /* The server has the keys now: they leave the page. */
      taken: function () {
        forget();
        given.forEach(function (g) { form.querySelector('[name="' + g.key + 'K"]').value = ''; });
      },
      then: function () { usedSaved = false; typedFolders = {}; move(body, 'checking', {}, 1); },
      refused: function (err) {
        var app = err.error === 'bad_url' && err.data && err.data.app;
        if (!APPS[app]) return false;
        ui.refuse(form, app + 'A', ui.say(err, 'mediaman can’t use that address.'));
        return true;
      },
    });
  }

  function form(body, d) {
    var forget;
    return {
      lead: 'This only reads from them. Leave one empty if you don’t use it. Each key is in that app, under Settings, General.',
      html: '<div class="fs-apps">' + appFields('radarr', d) + appFields('sonarr', d) + '</div>' + tmdbWarning(body.ctx) + LINE,
      acts: main('See what comes over') + other('Back', 'data-go="' + resting(body.ctx.state.library) + '" data-dir="-1"'),
      wire: function (el) {
        forget = ui.draft(el, 'arr');
        ['radarr', 'sonarr'].forEach(function (key) {
          var input = el.querySelector('[name="' + key + 'A"]');
          input.addEventListener('input', function () {
            var help = el.querySelector('[data-field="' + key + 'A"] .fs-help');
            var hint = LOCAL.test(input.value.trim()) ? LOCAL_HINT : '';
            help.setAttribute('data-help', hint);
            help.textContent = hint;
          });
        });
        if (d.said) say(el, d.said);
        /* To the field that was refused, rather than the first empty one. */
        if (d.bad) body.after(0, function () { el.querySelector('[name="' + d.bad.field + '"]').focus(); });
      },
      submit: function (el, btn) { connect(body, el, btn, forget); },
    };
  }

  function checking(body) {
    return {
      lead: 'Nothing changes yet. This can take a few minutes.',
      html: progress('Reading what they have') + LINE,
      acts: other('Cancel', 'data-stop'),
      wire: function (el) {
        var stop = el.querySelector('[data-stop]');
        stop.addEventListener('click', function () {
          cancel(body, el, stop, function () {
            if (usedSaved) move(body, resting(body.ctx.state.library), {}, -1);
            else move(body, 'form', { dropped: true }, -1);
          });
        });
        watch(body, el);
      },
    };
  }

  /* ── What comes over ── */

  /* A folder where mediaman runs, named as theirs is. */
  function example(root) {
    return '/media/' + root.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop();
  }

  function folders(roots, refused) {
    if (!roots.length) return '';
    /* Why the folders typed did not do goes under the one it names, else the first. */
    var tried = roots.filter(function (r) { return !r.present && typedFolders[r.was || r.path]; });
    var blamed = refused && (tried.filter(function (r) { return refused.message.indexOf(typedFolders[r.was || r.path]) > -1; })[0] || tried[0]);
    return '<h4 class="fs-sub">Folders</h4><div class="fs-list">' + roots.map(function (r, i) {
      /* Missing, or there with none of the titles' files in it. */
      var note = !r.present ? 'mediaman can’t see your files there' : r.was ? 'Was ' + esc(r.was) : '';
      var line = '<div class="fs-line">' + ui.mark(r.present ? 'ok' : 'bad') + '<span class="fs-line__t"><code>' + esc(r.path) + '</code>' +
        (note ? '<small>' + note + '</small>' : '') + '</span></div>';
      if (r.present) return line;
      /* One typed before comes back with what was typed, under why it did not do. */
      var typed = typedFolders[r.was || r.path];
      var error = r === blamed ? retold(refused.message) : r.was ? 'mediaman can’t find your files there either.' : '';
      return line + '<div class="fs-line fs-line--f">' +
        ui.field({ name: 'map' + i, label: 'Where is it here?', value: typed || (r.was ? r.path : ''), placeholder: example(r), mono: true, help: 'The same folder, as set where mediaman runs.', error: error }) +
        '<button type="button" class="btn btn--secondary" data-map="' + i + '">Look again</button></div>';
    }).join('') + '</div>';
  }

  /* Tries again with the folders typed here, using the keys the job still holds. */
  function remap(body, el, btn, roots, at) {
    var pairs = [];
    if (!ui.val(el, 'map' + at)) { ui.refuse(el, 'map' + at, 'Enter the folder.'); return; }
    for (var i = 0; i < roots.length; i++) {
      var r = roots[i], typed = r.present ? '' : ui.val(el, 'map' + i);
      if (typed && typed.charAt(0) !== '/') { ui.refuse(el, 'map' + i, 'Start it with a slash, such as ' + example(r) + '.'); return; }
      /* What was mapped already stays mapped. */
      if (typed) {
        typedFolders[r.was || r.path] = typed;
        pairs.push((r.was || r.path) + '=' + typed);
      } else if (r.was) pairs.push(r.was + '=' + r.path);
    }
    send(body, el, btn, {
      url: JOBS + '/' + encodeURIComponent(body.ctx.job.job.id) + '/map', body: { root_map: pairs.join('\n') }, words: 'Looking…', ask: LOOK,
      then: function () { move(body, 'checking'); },
      refused: function (err) {
        if (err.status === 404) { move(body, 'expired'); return true; }
        if (err.error !== 'bad_root_map') return false;
        ui.refuse(el, 'map' + at, ui.say(err, 'mediaman can’t use that folder.'));
        return true;
      },
    });
  }

  function ready(body) {
    var job = body.ctx.job.job, sum = job.summary || {};
    /* A folder no title of theirs goes in says nothing here and asks nothing of anybody. */
    var roots = (sum.roots || []).filter(function (r) { return r.titles !== 0; });
    var lost = roots.some(function (r) { return !r.present; });
    return {
      html: counts([[sum.movies, 'film', 'films'], [sum.series, 'show', 'shows'], [sum.wanted, 'still wanted', 'still wanted'],
        [(sum.profiles || []).length, 'quality profile', 'quality profiles']]) +
        folders(roots, job.error) + titles(sum.skipped_total, 'title stays behind', 'titles stay behind', sum.skipped) +
        titles(sum.partial_total, 'title comes over, with something to know', 'titles come over, with something to know', sum.partial) +
        '<h4 class="fs-sub">Two things first, so nothing downloads twice</h4><ol class="fs-how fs-how--tight">' +
        '<li><span>In Radarr and Sonarr, switch off every indexer.</span></li><li><span>Let NZBGet’s queue finish, or empty it.</span></li></ol>' +
        '<p class="fs-note">Indexers, NZBGet, custom formats and history aren’t copied, and no file is moved.' +
        (body.ctx.place === 'setup' ? ' You connect downloads here next.' : '') + '</p>' + LINE,
      acts: main('Both done, bring it over', lost) + other('Not now', 'data-drop'),
      wire: function (el) {
        /* Kept as it is typed, so that opening another row does not lose it. */
        el.addEventListener('input', function (e) {
          var at = /^map(\d+)$/.exec(e.target.getAttribute('name') || '');
          if (!at) return;
          var root = roots[at[1]], words = e.target.value.trim();
          if (words) typedFolders[root.was || root.path] = words;
          else delete typedFolders[root.was || root.path];
        });
        var drop = el.querySelector('[data-drop]');
        drop.addEventListener('click', function () {
          cancel(body, el, drop, function () { move(body, resting(body.ctx.state.library), {}, -1); });
        });
        el.querySelectorAll('[data-map]').forEach(function (btn) {
          var i = Number(btn.getAttribute('data-map'));
          btn.addEventListener('click', function () { remap(body, el, btn, roots, i); });
          el.querySelector('[name="map' + i + '"]').addEventListener('keydown', function (e) {
            if (e.key !== 'Enter') return;
            e.preventDefault();
            remap(body, el, btn, roots, i);
          });
        });
      },
      submit: function (el, btn) {
        send(body, el, btn, {
          url: JOBS + '/' + encodeURIComponent(job.id) + '/apply', body: {}, words: 'Starting…', ask: BRING,
          then: function () { move(body, 'moving', {}, 1); },
          refused: function (err) {
            if (err.status !== 404) return false;
            move(body, 'expired');
            return true;
          },
        });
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
        /* The stage goes when the job has stopped, which the watcher sees. */
        stop.addEventListener('click', function () { cancel(body, el, stop); });
        watch(body, el);
      },
    };
  }

  function moving(body) {
    return atWork(body, 'You can carry on. This keeps going even if you close the page, though not through a restart of mediaman.', 'Adding films and shows');
  }

  function adopting(body) {
    return atWork(body, 'Your files stay as they are. mediaman only learns what you have, so it’s never downloaded twice.', 'Reading your library from Plex');
  }

  /* ── What it came to ── */

  function stopped(body) {
    var library = body.ctx.state.library, came = library.came;
    return {
      title: 'Stopped',
      lead: came ? plural(came, 'title', 'titles') + ' came over and ' + (came === 1 ? 'stays' : 'stay') + '.' +
        (library.open ? ' Carry on whenever you like: only the rest is added.' : '') : 'Nothing came over.',
      html: LINE,
      acts: library.open ? main('Carry on') + other('That’s enough', 'data-enough') : '',
      wire: function (el) {
        var enough = el.querySelector('[data-enough]');
        if (enough) enough.addEventListener('click', function () { body.done(); });
      },
      submit: function (el, btn) { bring(body, el, btn); },
    };
  }

  function partly(sum) {
    return titles(sum.partial_total, 'title came in, with something to know', 'titles came in, with something to know', sum.partial);
  }

  function specials(n) {
    if (!n) return '';
    return '<p class="fs-note">' + plural(n, 'special was left out: TMDB numbers it otherwise.', 'specials were left out: TMDB numbers them otherwise.') + '</p>';
  }

  /* What another reading may still bring in: titles, and whole libraries. */
  function stillToRead(sum) {
    if (!sum.owed_total) return '';
    return ui.msg('Not everything could be read yet.', num(sum.owed_total) + ' still to read:', 'warn') + lines(sum.owed_total, sum.owed);
  }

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

  function appNames(library) {
    return library.apps.filter(function (a) { return APPS[a]; }).map(function (a) { return APPS[a].name; });
  }

  /* What a move left out, else the other app, while a move may still start. */
  function theOtherApp(library) {
    if (more(library)) return other('Bring in the rest', 'data-bring', 'secondary');
    var names = appNames(library);
    if (!library.open || names.length !== 1) return '';
    return other('Bring over from ' + (names[0] === 'Radarr' ? 'Sonarr' : 'Radarr') + ' too', 'data-bring', 'secondary');
  }

  function moved(body) {
    var state = body.ctx.state, library = state.library, job = body.ctx.job && body.ctx.job.job;
    var sum = job && job.kind === 'arr' && job.state === 'done' && job.summary;
    var names = appNames(library);
    var view = {
      acts: (unfound(library) ? main('Read it again') : library.unread ? main('Read it from Plex') : '') +
        onward(body.ctx, unfound(library) || library.unread) + theOtherApp(library),
      wire: function (el) { wireBring(body, el); wireOnward(body, el); },
      submit: function (el, btn) { read(body, el, btn); },
    };
    if (!sum) {
      view.lead = library.came ? plural(library.came, 'title', 'titles') + ' came over' + (names.length ? ' from ' + names.join(' and ') : '') + '.' : 'Your library is brought over.';
      view.html = notRead(library) + LINE;
      return view;
    }
    var behind = sum.skipped_total;
    var connected = !state.progress.missing.some(function (m) { return m === 'client' || m === 'indexer'; });
    var wanted = !sum.wanted ? '' : plural(sum.wanted, 'title is', 'titles are') + ' still wanted. ' +
      (state.mode === 'off' ? 'Downloading is switched off, so mediaman doesn’t look for them yet. '
        : 'mediaman looks for ' + (sum.wanted === 1 ? 'it' : 'them') + ' once downloads are ' + (connected ? 'running' : 'connected') + '. ');
    view.title = behind ? 'Brought over. ' + plural(behind, 'title stays', 'titles stay') + ' behind'
      : sum.partial_total ? 'Brought over' : 'It’s all here';
    view.lead = wanted + 'You can stop ' + (names.join(' and ') || 'Sonarr and Radarr') + ' now.';
    view.html = counts([[sum.movies, 'film', 'films'], [sum.series, 'show', 'shows']]) +
      titles(behind, 'title, and why', 'titles, and why', sum.skipped) + partly(sum) + notes(sum) + notRead(library) + LINE;
    return view;
  }

  function readWarning(ctx) {
    return tmdbWarning(ctx, ' Read your library again once it’s connected.');
  }

  function adopted(body) {
    var state = body.ctx.state, library = state.library, job = body.ctx.job && body.ctx.job.job;
    var sum = (job && job.kind === 'plex' && job.state === 'done' && job.summary) || {};
    /* A reading that TMDB was missing from is still owed. */
    var owed = library.state === 'reading';
    var knows = [[sum.movies, 'film', 'films'], [sum.series, 'show', 'shows']].filter(function (c) { return c[0]; })
      .map(function (c) { return plural(c[0], c[1], c[2]); }).join(' and ');
    var kept = 'Nothing you have is fetched again.';
    var nothing = library.state === 'plex' && library.held === false;
    return {
      /* With nothing read and some still to read, no reading and no new episodes can be claimed. */
      lead: nothing ? 'mediaman read your Plex library and found no films or shows.'
        : !knows && sum.owed_total ? kept
        : (knows ? 'mediaman knows your ' + knows + '.' : 'mediaman has read your Plex library.') + ' ' + kept + ' New episodes come by themselves.',
      html: titles(sum.skipped_total, 'title couldn’t be matched', 'titles couldn’t be matched', sum.skipped) +
        partly(sum) + specials(sum.specials) + stillToRead(sum) + (owed ? notFound(library) + readWarning(body.ctx) : '') +
        (nothing ? ui.msg('What to check', 'That your Plex libraries hold films or shows, that the disk they’re on is there, and that Plex and mediaman see the same folders.', 'warn') : '') + notRead(library) + LINE,
      acts: (owed || unfound(library) || nothing ? main('Read it again') : library.unread ? main('Read it from Plex') : '') +
        onward(body.ctx, owed || unfound(library) || nothing || library.unread) +
        (library.open ? other(more(library) ? 'Bring in the rest' : 'Bring over from Sonarr or Radarr', 'data-bring', 'secondary') : ''),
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
        (body.ctx.state.library.open ? other('Bring over from Sonarr or Radarr', 'data-bring', 'secondary') : ''),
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

  /* Tries the move again on the keys the job still holds. */
  function retry(body, el, btn) {
    send(body, el, btn, {
      url: JOBS + '/' + encodeURIComponent(body.ctx.job.job.id) + '/map', body: { root_map: '' }, words: 'Looking…', ask: LOOK,
      then: function () { move(body, 'checking'); },
      refused: function (err) {
        if (err.status !== 404) return false;
        move(body, 'expired');
        return true;
      },
    });
  }

  function failed(body) {
    var job = body.ctx.job.job, library = body.ctx.state.library, arr = job.kind === 'arr';
    var came = arr ? library.came : 0;
    var may = !arr || library.open;
    var silent = /^(Sonarr|Radarr)\b.*(could not be reached|did not answer)/.exec(job.error.message);
    /* The server's closing sentence about what is kept is said here, with its number. */
    var said = retold(job.error.message.replace(/\s*What was adopted before this is kept.*$/, ''));
    if (came) said += ' ' + plural(came, 'title', 'titles') + ' came over and ' + (came === 1 ? 'stays' : 'stay') + '.' + (may ? ' Try again to add the rest.' : '');
    return {
      html: ui.msg(!came ? 'That didn’t work' : silent ? silent[1] + ' stopped answering' : 'It stopped partway', esc(said)) + LINE,
      /* With nothing saved, trying again is the form already. */
      acts: may ? main('Try again') + (arr && (job.held || savedApps(body.ctx)) ? other('Change the addresses', 'data-go="form" data-dir="1"') : '') : '',
      submit: function (el, btn) {
        if (job.held) retry(body, el, btn);
        else if (arr) bring(body, el, btn);
        else read(body, el, btn);
      },
    };
  }

  function expired(body) {
    return {
      html: ui.msg('The keys are kept for 30 minutes only', 'Nothing has changed. ' + (savedApps(body.ctx) ? 'Check again to carry on.' : 'Enter them again to carry on.'), 'warn') + LINE,
      acts: main(savedApps(body.ctx) ? 'Check again' : 'Enter them again'),
      submit: function (el, btn) { bring(body, el, btn); },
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
      ask: ask, form: form, checking: checking, ready: ready, moving: moving, stopped: stopped, moved: moved,
      adopting: adopting, adopted: adopted, unread: unread, empty: empty, failed: failed, expired: expired, elsewhere: elsewhere,
    },
  });
})();
