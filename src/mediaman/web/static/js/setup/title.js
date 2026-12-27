/**
 * setup/title.js — the first title: pick one, then watch it come. It can be picked before there
 * is anything to download with: the server holds the search until NZBGet and an indexer are
 * connected. How it is doing is told in the words of Downloads (say.js).
 *
 * Requires: setup/ui.js, downloads/say.js.
 *
 *   ctx.first                 {phase, title} of the title being watched, for the page's heading
 */
(function () {
  'use strict';

  var setup = MM.setup, ui = setup.ui, esc = ui.esc;
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';
  var SCAN = { what: 'read your Plex library' };
  var HEAD = 'What would you like to watch first?';
  var NEEDED = { nzbget: 'NZBGet', indexer: 'an indexer' };
  var POINTS = [['search', 'Found'], ['download', 'Downloaded'], ['file', 'Filed'], ['ready', 'In Plex']];
  var AT = { waits: -1, search: 0, none: 0, download: 1, stuck: 1, file: 2, ready: 4 };
  var BAR = { waits: 0, search: 0.04, none: 0.04, stuck: 0.2, file: 0.5, ready: 1 };
  /* How the last search can end with nothing to show for it. */
  var NOTHING = ['none_found', 'none_taken', 'no_space', 'daily_limit', 'unavailable', 'failed'];
  var MOVING_MS = 5000, IDLE_MS = 30000, TYPING_MS = 300, STALLED_MS = 180000, SHOWN = 6;

  /* The parts downloading still needs: never entered, or saved and not working. */
  function missing(ctx) {
    return setup.partsOf(ctx.state, ctx.downloading, ctx.job).missing.filter(function (m) { return NEEDED[m]; });
  }

  /* Whether what the title needs was never entered at all. */
  function unentered(state) {
    return ((state.progress && state.progress.missing) || []).some(function (m) { return m === 'client' || m === 'indexer'; });
  }

  function press(key, what, body) {
    return MM.api.post('/api/downloads/' + encodeURIComponent(key) + '/' + what, body || {});
  }

  function choosing(ctx) {
    var s = ctx.state;
    return s.tmdb && s.library.read && s.kinds.length ? 'pick' : 'wait';
  }

  function start(ctx) {
    if (ctx.state.mode !== 'on') return 'none';
    return ctx.state.first ? 'track' : choosing(ctx);
  }

  /* A title's picture, over a drawn box where there is none or it fails (broken-poster.js). */
  function poster(t) {
    return '<span class="watch-card__poster" data-tint="0"' + (t.kind === 'movie' ? '' : ' data-tv') + (t.poster_url ? '' : ' data-noart') + '>' +
      (t.poster_url ? '<img src="' + esc(t.poster_url) + '" alt="" decoding="async" data-broken-on-error>' : '') + '</span>';
  }

  /* A card's title, a box for each word, as watch/core.js builds it. */
  function cardTitle(title) {
    return '<span class="watch-card__title">' + String(title).trim().split(/\s+/).map(function (word) {
      return '<span class="watch-card__word">' + esc(word) + '</span>';
    }).join(' ') + '</span>';
  }

  /* ── Before one can be chosen ── */

  function none(body) {
    return {
      title: 'Your first title',
      lead: 'Downloading is switched off.',
    };
  }

  function wait(body) {
    function why(s) {
      if (!s.tmdb) return 'Connect TMDB first, then choose.';
      return s.library.read ? 'You can choose once a library has a folder.' : 'You can choose once mediaman has read your library.';
    }
    return {
      title: HEAD,
      lead: why(body.ctx.state),
      html: '<div data-bar tabindex="-1"></div><p class="fs-bad" role="alert" data-bad></p>',
      wire: function (form) {
        var slot = form.querySelector('[data-bar]'), lead = form.querySelector('.fs-lead'), bad = form.querySelector('[data-bad]');
        var live = body.live(), asked = false, refused = false, drawn = '';
        function scan(options) { return MM.api.post('/api/setup/import/plex/scan', undefined, options); }
        slot.addEventListener('click', function (e) {
          if (!e.target.closest('[data-scan]')) return;
          bad.textContent = '';
          MM.reauth.run(scan, SCAN).then(function () {
            refused = false;
            return body.ctx.reload();
          }).catch(function (err) {
            if (live() && (!err || err.error !== 'reauth_cancelled')) bad.textContent = MM.api.messageOf(err, NO_ANSWER);
          });
        });
        body.watch(function (ctx) {
          if (start(ctx) !== 'wait') { body.go(start(ctx)); return; }
          var job = ctx.job && ctx.job.job;
          var going = job && (job.state === 'running' || job.state === 'applying');
          /* The read that follows saving the libraries is lost with a restart, and nothing else
             would read them: it is asked for again. */
          /* A move that still holds its keys reads them itself. */
          var waits = job && job.held;
          if (!asked && ctx.job && !going && !waits && !ctx.job.elsewhere && !ctx.state.library.read && ctx.state.plex.state === 'ok') {
            asked = true;
            /* Nobody pressed anything, so no question is asked: the button below asks it. */
            scan({ ask: false }).then(function () { return ctx.reload(); }, function (err) {
              if (!live() || !err || err.error !== 'reauth_required') return;
              refused = true;
              ctx.emit();
            }).catch(function () {});
          }
          ui.text(lead, why(ctx.state) + (refused && !going ? ' Your files stay as they are.' : ''));
          var counted = going && job.total > 1;
          var shown = going
            ? '<div class="fs-prog"><div class="fs-prog__t"><b>Reading your library</b><span>' +
              (counted ? ui.num(job.done) + ' of ' + ui.num(job.total) : '') + '</span></div>' +
              '<progress class="fs-bar" aria-label="Reading your library"' + (counted ? ' max="' + job.total + '" value="' + job.done + '"' : '') + '></progress></div>'
            : refused ? '<button type="button" class="btn btn--secondary btn--lg" data-scan>Read my library</button>' : '';
          /* Drawn again unchanged, the button would take the keyboard with it. */
          if (shown === drawn) return;
          var held = slot.contains(document.activeElement);
          slot.innerHTML = drawn = shown;
          if (held) slot.focus({ preventScroll: true });
        });
      },
    };
  }

  /* ── Choosing ── */

  /* Films and shows in turn, none still in the cinemas or of this year, none already here or on its
     way. */
  function suggested(rows, kinds) {
    var year = new Date().getFullYear();
    var lists = ['popular_movies', 'popular_tv'].map(function (id) {
      var row = (rows || []).filter(function (r) { return r.id === id; })[0];
      return ((row && row.items) || []).filter(function (c) { return offered(c, kinds) && c.year && c.year < year && !c.in_library; });
    });
    var out = [];
    for (var i = 0; out.length < SHOWN && (i < lists[0].length || i < lists[1].length); i++) {
      lists.forEach(function (l) { if (l[i] && out.length < SHOWN) out.push(l[i]); });
    }
    return out;
  }

  function offered(card, kinds) {
    return kinds.indexOf(card.kind === 'movie' ? 'movie' : 'tv') > -1 && !card.download_state;
  }

  function card(c, i) {
    var about = c.held ? 'Already in your library'
      : (c.kind === 'movie' ? 'film' : 'show, first season') + (c.year ? ', ' + c.year : '');
    var kind = c.kind === 'movie' ? 'Movie' : 'TV';
    var sub = c.held ? about : kind + (c.year ? ' · ' + esc(c.year) : '');
    return '<button type="button" class="watch-card fs-title" data-i="' + i + '"' + (c.held ? ' disabled' : '') +
      ' aria-label="' + esc(c.held ? c.title + ', ' + about : 'Get ' + c.title + ', ' + about) + '">' + poster(c) +
      cardTitle(c.title) + '<span class="watch-card__sub">' + sub + '</span></button>';
  }

  function pick(body) {
    return {
      title: HEAD,
      lead: 'Pick one and mediaman gets it.',
      html: '<div class="fs-find">' + ui.icon('i-magnifying-glass') +
        '<input class="inp" type="search" name="q" aria-label="Search films and shows" placeholder="Search films and shows" autocomplete="off"></div>' +
        '<div class="fs-titles"><p class="fs-none"><span class="btn-spinner" aria-hidden="true"></span><span class="sr-only">Looking</span></p></div>' +
        '<p class="fs-bad" role="alert"></p>',
      wire: function (form) { picker(body, form); },
      submit: function (form) {
        /* Enter takes the first of what was searched for, never of what was only suggested. */
        var first = form.querySelector('[data-i]:not([disabled])');
        var grid = form.querySelector('.fs-titles');
        if (first && grid.getAttribute('data-for') && grid.getAttribute('data-for') === ui.val(form, 'q')) first.click();
      },
    };
  }

  function picker(body, form) {
    var ctx = body.ctx, live = body.live();
    var input = form.querySelector('[name="q"]'), grid = form.querySelector('.fs-titles'), bad = form.querySelector('.fs-bad');
    var shown = [], popular = null, asked = 0, typing = 0, busy = false;

    function draw(cards, empty, term) {
      shown = cards;
      grid.setAttribute('data-for', term || '');
      grid.innerHTML = cards.length ? cards.map(card).join('') : '<p class="fs-none">' + esc(empty) + '</p>';
    }

    function suggest() {
      if (popular) draw(popular, 'Search for a film or a show.');
    }

    function search(term) {
      var turn = ++asked;
      MM.api.get('/api/watch/search/tmdb?q=' + encodeURIComponent(term) + '&every_held=1').then(function (answer) {
        if (!live() || turn !== asked) return;
        var kinds = ctx.state.kinds;
        var cards = answer.items.filter(function (c) { return offered(c, kinds); })
          .concat(answer.held.map(function (c) { return Object.assign({}, c, { held: true }); }));
        bad.textContent = '';
        draw(cards.slice(0, SHOWN), 'Nothing called “' + term + '”.', term);
      }, function (err) {
        if (!live() || turn !== asked) return;
        /* What the last search found, or did not, says nothing of this one. */
        grid.style.minHeight = '';
        draw([], '');
        bad.textContent = MM.api.messageOf(err, NO_ANSWER);
      });
    }

    function load() {
      MM.api.get('/api/watch/discover').then(function (answer) {
        if (!live()) return;
        popular = suggested(answer.rows, ctx.state.kinds);
        if (!input.value.trim()) suggest();
      }, function (err) {
        if (!live()) return;
        popular = [];
        bad.textContent = MM.api.messageOf(err, NO_ANSWER);
        if (!input.value.trim()) suggest();
      });
    }

    input.addEventListener('input', function () {
      var term = input.value.trim();
      window.clearTimeout(typing);
      asked += 1;
      bad.textContent = '';
      /* Fewer results leave the page as tall as it was. */
      if (!term) { grid.style.minHeight = ''; suggest(); return; }
      if (!grid.style.minHeight) grid.style.minHeight = grid.offsetHeight + 'px';
      typing = window.setTimeout(function () { if (live()) search(term); }, TYPING_MS);
    });

    grid.addEventListener('click', function (e) {
      var button = e.target.closest('[data-i]');
      if (!button || busy || button.disabled) return;
      var c = shown[Number(button.getAttribute('data-i'))];
      var kind = c.kind === 'movie' ? 'movie' : 'tv';
      var id = Number(c.ref.split('-').pop());
      var send = { media_type: kind, tmdb_id: id, title: c.title };
      if (kind === 'tv') { send.monitored_seasons = [1]; send.search_seasons = [1]; }
      var held = form.contains(document.activeElement);
      busy = true;
      button.setAttribute('aria-busy', 'true');
      bad.textContent = '';
      MM.api.post('/api/search/download', send).then(function () {
        return ctx.reload().catch(function () {}).then(function () {
          if (!live()) return;
          body.go('track', { first: { key: kind + '-' + id, kind: kind, title: c.title, year: c.year, poster_url: c.poster_url } }, 1);
          if (held) body.focus();
        });
      }, function (err) {
        busy = false;
        button.removeAttribute('aria-busy');
        if (live()) bad.textContent = MM.api.messageOf(err, NO_ANSWER);
      });
    });

    /* While one is being asked for, the click goes on by itself to the one that was picked. */
    body.watch(function (now) {
      if (!busy && start(now) !== 'pick') body.go(start(now));
    });
    load();
  }

  /* ── Watching it come ── */

  /* Where the title is, and what to say of it. */
  function look(ctx, item, outage, note) {
    var D = MM.downloads;
    var waiting = missing(ctx);
    /* One under way is told as Downloads tells it; and where Downloads says why nothing moves,
       those words stand, unless something was never entered. */
    var under = !!item && (!!item.stuck || ['downloading', 'almost_ready', 'ready'].indexOf(item.state) > -1);
    if (waiting.length && !under && (!outage || unentered(ctx.state))) {
      return { at: 'waits', say: 'Starts once you’ve connected ' + waiting.map(function (m) { return NEEDED[m]; }).join(' and ') + '.' };
    }
    var told = outage && D.outage(outage, true);
    var down = told && (told.line ? told.title + '. ' + told.line : told.title);
    /* The Downloads row is where NZBGet is put right. */
    var fix = outage === 'client' || outage === 'paused' ? 'nzbget' : null;
    if (!item) return { at: 'search', say: down || (outage === undefined ? '' : 'Looking for a copy.'), fix: fix };
    if (item.state === 'ready' && !item.arriving) return { at: 'ready', say: 'Ready to watch' };
    if (item.stuck) return { at: 'stuck', say: D.why(item) };
    if (down) return { at: item.state === 'downloading' ? 'download' : 'search', say: down, fix: fix };
    if (item.state === 'downloading') return { at: 'download', say: D.pill(item, null, { percent: true }).text };
    var say = D.facts(item, outage, note) || D.say(item, outage, note).sub;
    if (item.state === 'almost_ready' || item.state === 'ready') return { at: 'file', say: say };
    return { at: !item.looking && NOTHING.indexOf(item.told) > -1 ? 'none' : 'search', say: say };
  }

  function track(body, d) {
    var mine = d.first || body.ctx.state.first;
    return {
      html: '<div class="fs-first"><span class="fs-first__p">' + poster(mine) + '</span><div class="fs-first__t"><h3>' + esc(mine.title) +
        '</h3><p data-sub></p><p class="fs-first__say" role="status"></p></div></div>' +
        '<div class="fs-track" aria-hidden="true"><div class="fs-track__bar"><i></i></div><ol>' +
        POINTS.map(function (p) { return '<li><span></span>' + p[1] + '</li>'; }).join('') + '</ol></div>' +
        '<div data-more></div><p class="fs-bad" role="alert"></p>',
      acts: '<span class="fs-acts__in" data-acts></span>',
      wire: function (form) { follow(body, form, mine); },
    };
  }

  function follow(body, form, mine) {
    var ctx = body.ctx, live = body.live();
    var say = form.querySelector('.fs-first__say'), sub = form.querySelector('[data-sub]');
    var points = form.querySelectorAll('.fs-track li'), bar = form.querySelector('.fs-track__bar i');
    var acts = form.querySelector('[data-acts]'), more = form.querySelector('[data-more]'), bad = form.querySelector('.fs-bad');
    /* outage stays undefined until Downloads has answered once: nothing is said of the title before. */
    var item = null, outage, note = '', shownActs = '', stalled = 0, turn = 0, waits = null;

    function moving() {
      if (!item) return !missing(ctx).length;
      return ['downloading', 'almost_ready', 'waiting_for_space'].indexOf(item.state) > -1 || !!item.looking;
    }

    function later() {
      var mineTurn = ++turn;
      body.after(moving() ? MOVING_MS : IDLE_MS, function () { if (mineTurn === turn) read(); });
    }

    function read() {
      if (document.hidden) { later(); return; }
      var mineTurn = ++turn;
      MM.api.get('/api/downloads').then(function (answer) {
        if (!live() || mineTurn !== turn) return;
        take(answer);
        later();
      }, function () {
        if (live() && mineTurn === turn) later();
      });
    }

    function take(answer) {
      var found = answer.items.filter(function (i) { return i.key === mine.key; })[0];
      outage = answer.outage;
      note = answer.setup;
      /* With the downloader away the list is empty: the last heard of it stands. */
      item = found || (outage ? item : null);
      var at = paint();
      var phase = at === 'stuck' ? 'failed' : at === 'ready' || at === 'none' || at === 'waits' ? at : 'way';
      if (!ctx.first || ctx.first.phase !== phase) {
        ctx.first = { phase: phase, title: mine.title };
        ctx.emit();
      }
    }

    function paint() {
      var now = look(ctx, item, outage, note);
      var percent = (item && item.percent) || 0;
      var i = AT[now.at];
      ui.text(sub, mine.kind === 'movie' ? 'Film' + (mine.year ? ', ' + mine.year : '')
        : 'Show, ' + (item && item.season ? 'season ' + item.season : 'first season'));
      ui.text(say, now.say);
      say.className = 'fs-first__say' + (now.at === 'ready' ? ' is-ready' : now.at === 'stuck' ? ' is-failed' : '');
      points.forEach(function (li, k) {
        li.className = k < i ? 'is-ok' : k === i ? (now.at === 'none' ? 'is-warn' : now.at === 'stuck' ? 'is-bad' : 'is-now') : '';
      });
      bar.style.transform = 'scaleX(' + (now.at === 'download' ? 0.125 + percent / 400 : BAR[now.at]) + ')';

      stalled = now.at === 'download' && !percent && !outage ? stalled || Date.now() : 0;
      var late = stalled && Date.now() - stalled >= STALLED_MS;
      if (late !== !!more.firstChild) {
        more.innerHTML = late ? '<div class="fs-tell fs-tell--in" role="status"><p>Nothing has arrived yet. In NZBGet, open Settings, ' +
          'News-servers, and test the server there.</p></div>' : '';
      }
      buttons(now.at, now.fix);
      return now.at;
    }

    function buttons(at, fix) {
      var again = item && item.stuck && item.can.indexOf('another') > -1;
      var play = at === 'ready' && item.play;
      var key = play ? 'watch' : again ? 'again' : fix ? 'fix' : 'other';
      if (key === shownActs) return;
      shownActs = key;
      var held = acts.contains(document.activeElement);
      acts.innerHTML = play
        ? '<button type="button" class="btn btn--primary btn--lg" data-watch>' + ui.icon('i-play') + 'Watch it</button>'
        : (again ? '<button type="button" class="btn btn--primary btn--lg" data-again>Try again</button>' : '') +
          (key === 'fix' ? '<button type="button" class="btn btn--primary btn--lg" data-fix>Check NZBGet</button>' : '') +
          '<button type="button" class="btn btn--ghost btn--lg" data-other>Choose another</button>';
      var watch = acts.querySelector('[data-watch]');
      if (watch) watch.addEventListener('click', function () {
        if (ctx.place === 'setup') ctx.finish(item.play);
        else window.location.assign(item.play);
      });
      var row = acts.querySelector('[data-fix]');
      if (row) row.addEventListener('click', function () { ctx.show('nzbget'); });
      var retry = acts.querySelector('[data-again]');
      if (retry) retry.addEventListener('click', function () { tryAgain(retry); });
      var other = acts.querySelector('[data-other]');
      if (other) other.addEventListener('click', function () { chooseAnother(other); });
      if (held) acts.querySelector('button').focus({ preventScroll: true });
    }

    function tryAgain(btn) {
      var undo = ui.busy(btn, 'Trying…');
      bad.textContent = '';
      press(mine.key, 'another', { smaller: false }).then(function (answer) {
        if (!live()) return;
        undo();
        take(answer);
        later();
      }, function (err) {
        if (!live()) return;
        undo();
        bad.textContent = MM.api.messageOf(err, NO_ANSWER);
      });
    }

    function chooseAnother(btn) {
      var held = form.contains(document.activeElement), undo = ui.busy(btn, 'One moment…');
      function chosen() {
        ctx.first = null;
        return ctx.reload().catch(function () {}).then(function () {
          if (!live()) return;
          body.go(choosing(ctx), {}, -1);
          if (held) body.focus();
        });
      }
      bad.textContent = '';
      /* A read on its way would tell the heading of the title being let go. */
      turn += 1;
      press(mine.key, 'forget').then(chosen, function (err) {
        if (err && err.error === 'gone') return chosen();
        if (!live()) return;
        later();
        undo();
        bad.textContent = MM.api.messageOf(err, NO_ANSWER);
      });
    }

    /* A part connected or lost elsewhere on the page changes what is waited for. */
    body.watch(function (now) {
      if (now.state.mode !== 'on') { body.go('none'); return; }
      var held = missing(now).join();
      var changed = held !== waits;
      waits = held;
      paint();
      if (changed) read();
    });
  }

  setup.part('title', {
    start: start,
    stages: { none: none, wait: wait, pick: pick, track: track },
  });
})();
