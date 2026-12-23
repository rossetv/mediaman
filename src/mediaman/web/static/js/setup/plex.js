/**
 * setup/plex.js — the Plex part: signing in (or an address and a token), then which libraries,
 * what each holds and where its folder is.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var ui = MM.setup.ui;
  var esc = ui.esc;

  var POLL_MS = 2000;
  var LEAD = 'mediaman plays what’s on your Plex server and puts new titles there.';
  var LOCAL = /^(https?:\/\/)?(localhost|127\.|\[::1\])/i;
  var LOCAL_HINT = 'Inside mediaman, localhost is mediaman itself unless it shares this machine’s network. Use the machine’s address, such as 192.168.1.20.';
  var EXAMPLES = { movie: '/media/films', tv: '/media/tv', anime: '/media/anime' };
  /* What the password box says where its own words, of changing credentials, would not be true. */
  var CONNECT = { descText: 'Enter your password to connect Plex to mediaman.', confirmLabel: 'Confirm' };
  var KEEP = { descText: 'Enter your password to save which Plex libraries mediaman uses, and where their folders are.' };

  /* Why a sign-in ended, as a headline and what to do. */
  var BAD = {
    blocked: ['Your browser stopped the Plex page from opening', 'Allow it for this page, or press the button again.'],
    expired: ['The sign-in ran out of time', 'Plex keeps it open for a few minutes.'],
    no_server: ['This Plex account has no server', 'Sign in as the person who set the server up.'],
    plex_unavailable: ['plex.tv can’t be reached', 'Check mediaman’s internet connection.'],
    signin_rejected: ['Plex didn’t accept the sign-in', 'Sign in again.'],
    save_failed: ['mediaman couldn’t save your server', 'Sign in again. If it keeps happening, look at mediaman’s log.'],
    busy: ['Too many sign-ins in a row', 'Wait a while, then try again.'],
    stopped: ['The Plex sign-in stopped', 'Sign in again.'],
  };

  function reauth(request, words) { return MM.reauth.run(request, words); }

  function why(err, words) {
    if (err.error === 'reauth_cancelled') return 'Not done: this needs your password.';
    if (err.status === 429) return 'Too many tries in a row. Wait a minute, then try again.';
    return ui.say(err, words);
  }

  /* Draws another stage after a press: a button at work was disabled and lost the focus. */
  function move(body, stage, data, dir) {
    body.go(stage, data, dir);
    if (document.activeElement === document.body) body.focus();
  }

  /* What is saved stands even where reading it back fails. */
  function reread(ctx) { return ctx.reload().catch(function () {}); }

  function button(words, cls, attrs) {
    return '<button type="' + (attrs ? 'button' : 'submit') + '" class="btn btn--' + cls + ' btn--lg"' + (attrs || '') + '>' + words + '</button>';
  }

  /* ── Signing in ── */

  /* Opened by the press itself, before the server has answered, or a pop-up blocker stops it. */
  function openTab() {
    var tab = window.open('', '_blank');
    if (!tab) return null;
    tab.opener = null;
    try {
      tab.document.title = 'Opening Plex…';
      tab.document.documentElement.style.colorScheme = 'dark';
      tab.document.body.style.font = '16px system-ui, sans-serif';
      tab.document.body.style.margin = '24px';
      tab.document.body.textContent = 'Opening Plex…';
    } catch (e) { /* A browser that keeps the new tab apart: it opens blank until it is sent on. */ }
    return tab;
  }

  function sendTab(tab, url) {
    if (!tab || tab.closed) return false;
    try {
      /* A link, as setting its location would tell Plex the address of this page. */
      var link = tab.document.createElement('a');
      link.rel = 'noreferrer';
      link.href = url;
      tab.document.body.appendChild(link);
      link.click();
      return true;
    } catch (e) {
      return false;
    }
  }

  /* Asks how the sign-in goes until the stage is left or `on` says it has moved on. */
  function follow(body, id, on) {
    var live = body.live();
    function next() {
      body.after(POLL_MS, function () {
        if (document.hidden) { next(); return; }
        reauth(function () { return MM.api.get('/api/setup/plex/pin/' + encodeURIComponent(id)); }, CONNECT).then(function (r) {
          if (live() && on(r)) next();
        }, function (err) {
          if (!live()) return;
          /* A dropped answer is asked again; a refused one ends the sign-in. */
          if (err.error === 'network_error' || err.status === 429) next();
          else move(body, 'ask', err.error === 'reauth_cancelled' ? {} : { bad: 'stopped' });
        });
      });
    }
    next();
  }

  /* What an answer about the sign-in leads to; true while there is more to ask. */
  function heard(body, id, r) {
    if (r.state === 'ok') {
      var live = body.live();
      reread(body.ctx).then(function () { if (live()) move(body, 'libs', {}, 1); });
    } else if (r.state === 'failed') {
      var name = r.tried || (r.servers && r.servers.length === 1 && r.servers[0].name);
      move(body, 'ask', { bad: r.reason, server: name });
    } else if (r.state === 'choose') {
      move(body, 'servers', { id: id, servers: r.servers, tried: r.reason === 'unreachable' ? r.tried : null });
    } else {
      return true;
    }
    return false;
  }

  function badSignIn(d) {
    if (!d.bad) return '';
    var words = d.bad === 'unreachable'
      ? [esc(d.server || 'Your server') + ' didn’t answer', 'Check that it’s switched on and on this network, or use its address.']
      : BAD[d.bad] || BAD.stopped;
    return ui.msg(words[0], words[1]);
  }

  function ask(body, d) {
    return {
      lead: LEAD,
      html: badSignIn(d),
      acts: button(d.bad ? 'Try again' : 'Sign in with Plex', 'primary') +
        button('Use an address', 'ghost', ' data-go="hand" data-dir="1"'),
      submit: function () { move(body, 'wait', { tab: openTab() }); },
    };
  }

  function wait(body, d) {
    var url = '';
    function start(form) {
      var live = body.live(), tab = d.tab, again = form.querySelector('[data-again]');
      again.disabled = true;
      reauth(function () { return MM.api.post('/api/setup/plex/pin', {}); }, CONNECT).then(function (pin) {
        if (!live() || !sendTab(tab, pin.url)) {
          if (tab) tab.close();
          if (live()) move(body, 'ask', { bad: 'blocked' });
          return;
        }
        url = pin.url;
        again.disabled = false;
        follow(body, pin.id, function (r) {
          if (r.state === 'testing') {
            var names = (r.servers || []).map(function (s) { return s.name; }).join(', ');
            form.querySelector('.fs-msg b').textContent = 'Finding your server…';
            form.querySelector('.fs-msg span:not(.btn-spinner)').textContent = names ? 'Trying ' + names : 'Trying its addresses';
            again.disabled = true;
          }
          return heard(body, pin.id, r);
        });
      }, function (err) {
        if (tab) tab.close();
        if (!live()) return;
        if (err.error === 'reauth_cancelled') move(body, 'ask');
        else move(body, 'ask', { bad: err.status === 429 ? 'busy' : err.error === 'plex_unavailable' ? 'plex_unavailable' : 'stopped' });
      });
    }
    return {
      lead: LEAD,
      html: ui.msg('Finish signing in on the Plex page', 'This page carries on by itself.', 'now'),
      acts: button('Open it again', 'secondary', ' data-again') + button('Cancel', 'ghost', ' data-go="ask" data-dir="-1"'),
      wire: function (form) {
        form.querySelector('[data-again]').addEventListener('click', function () { window.open(url, '_blank', 'noopener,noreferrer'); });
        start(form);
      },
    };
  }

  /* "1.41.0" from Plex's "1.41.0.8992-8463ad060". */
  function shortVersion(v) { return String(v).split('.').slice(0, 3).join('.'); }

  function servers(body, d) {
    function choose(form, pick) {
      var live = body.live();
      var picks = form.querySelectorAll('.fs-pick');
      picks.forEach(function (p) { p.disabled = true; });
      var chevron = pick.querySelector('.fs-pick__c');
      var spinner = MM.dom.el('span', 'btn-spinner fs-pick__c', null, { 'aria-hidden': 'true' });
      chevron.replaceWith(spinner);
      /* Trying it draws nothing new: the server's spinner is already turning. */
      function on(r) { return heard(body, d.id, r); }
      reauth(function () {
        return MM.api.post('/api/setup/plex/pin/' + encodeURIComponent(d.id) + '/server', { server: Number(pick.getAttribute('data-server')) });
      }, CONNECT).then(function (r) {
        if (live() && on(r)) follow(body, d.id, on);
      }, function (err) {
        if (!live()) return;
        if (err.error === 'not_choosing') { follow(body, d.id, on); return; }
        picks.forEach(function (p) { p.disabled = false; });
        spinner.replaceWith(chevron);
        pick.focus();
        form.querySelector('[data-bad]').textContent = why(err, 'mediaman couldn’t try that server.');
      });
    }
    return {
      lead: 'You have more than one server.',
      html: (d.tried ? ui.msg(esc(d.tried) + ' didn’t answer', 'Check that it’s switched on and on this network, or choose another.') : '') +
        '<div class="fs-list">' + d.servers.map(function (s) {
          return '<button type="button" class="fs-pick" data-server="' + s.n + '">' + ui.tile('plex') + '<span class="fs-pick__t">' + esc(s.name) +
            (s.version ? '<small>Version ' + esc(shortVersion(s.version)) + '</small>' : '') + '</span>' + ui.icon('i-chevron-right', 'fs-pick__c') + '</button>';
        }).join('') + '</div><p class="fs-bad" role="alert" data-bad></p>',
      wire: function (form) {
        form.querySelectorAll('.fs-pick').forEach(function (pick) {
          pick.addEventListener('click', function () { choose(form, pick); });
        });
      },
    };
  }

  /* ── By address and token ── */

  function hand(body) {
    var forget;
    function connect(form, btn) {
      var url = ui.val(form, 'addr'), token = ui.val(form, 'tok');
      if (!url) { ui.refuse(form, 'addr', 'Enter the address of your Plex server.'); return; }
      if (!token) { ui.refuse(form, 'tok', 'Enter the token.'); return; }
      if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(url)) url = 'http://' + url;
      var live = body.live(), undo = ui.busy(btn, 'Connecting…'), line = form.querySelector('[data-bad]');
      var typed = { plex_url: url, plex_token: token };
      line.textContent = '';
      reauth(function () { return MM.api.post('/api/settings/test/plex', typed); })
        .then(function () { return reauth(function () { return MM.api.put('/api/settings', typed); }); })
        .then(function () {
          forget();
          form.querySelector('[name="tok"]').value = '';
          return reread(body.ctx).then(function () { if (live()) move(body, 'libs', {}, 1); });
        }, function (err) {
          if (!live()) return;
          undo();
          refused(form, line, err, url);
        });
    }
    function refused(form, line, err, url) {
      var code = String(err.error || '');
      if (code === 'auth_failed') { ui.refuse(form, 'tok', 'Plex refused this token. Copy it again.'); return; }
      if (code === 'reauth_cancelled' || code === 'network_error' || err.status === 429) {
        line.textContent = why(err);
        return;
      }
      var words = code === 'connection_refused' ? 'Couldn’t reach Plex there. Check the address and port, and that Plex is running.'
        : code === 'timeout' ? 'Plex didn’t answer in time. Is the address right, and is the machine on?'
          : code === 'not_plex' ? 'Something answered at that address, but it isn’t Plex. Check the port.'
            : ui.say(err, 'The check didn’t work. Check the address, then try again.');
      ui.refuse(form, 'addr', LOCAL.test(url) && code !== 'not_plex' ? LOCAL_HINT : words);
    }
    return {
      lead: 'Your server’s address, and a token that lets mediaman in.',
      html: ui.field({ name: 'addr', label: 'Address', placeholder: 'http://192.168.1.20:32400', inputmode: 'url' }) +
        ui.field({ name: 'tok', label: 'Token', type: 'password', help: 'In Plex, open any title, then ⋯, Get info, View XML. The token is at the end of the page’s address.' }) +
        '<p class="fs-bad" role="alert" data-bad></p>',
      acts: button('Connect', 'primary') + button('Sign in instead', 'ghost', ' data-go="ask" data-dir="-1"'),
      wire: function (form) {
        var addr = form.querySelector('[name="addr"]');
        function hint() {
          var help = form.querySelector('[data-field="addr"] .fs-help');
          var words = LOCAL.test(addr.value.trim()) ? LOCAL_HINT : '';
          help.setAttribute('data-help', words);
          help.textContent = words;
        }
        forget = ui.draft(form, 'plex');
        hint();
        addr.addEventListener('input', hint);
      },
      submit: connect,
    };
  }

  /* ── Libraries ── */

  /* What is typed for a library's folder, by server and library, in the page's memory alone. */
  var folders = {};

  /* Where new titles go: the first library that is on of each kind, in the order of their ids. */
  function takes(libs) {
    var first = {};
    libs.filter(function (l) { return l.on; }).sort(function (a, b) { return a.id < b.id ? -1 : 1; })
      .forEach(function (l) { if (!first[l.kind]) first[l.kind] = l.name; });
    var said = [['movie', 'films'], ['tv', 'shows'], ['anime', 'anime']]
      .filter(function (k) { return first[k[0]]; })
      .map(function (k, i) { return (i ? 'new ' : 'New ') + k[1] + (i ? ' to ' : ' go to ') + first[k[0]]; });
    return said.length ? said.join(', ') + '.' : '';
  }

  function many(n, one, more) {
    return typeof n === 'number' ? ui.num(n) + ' ' + (n === 1 ? one : more) : more.charAt(0).toUpperCase() + more.slice(1);
  }

  function holds(l) {
    if (l.kind === 'movie') return many(l.count, 'film', 'films');
    function option(kind, words) { return '<option value="' + kind + '"' + (l.kind === kind ? ' selected' : '') + '>' + words + '</option>'; }
    return '<span class="fs-kind"><select aria-label="What ' + esc(l.name) + ' holds">' + option('tv', many(l.count, 'show', 'shows')) +
      option('anime', typeof l.count === 'number' ? ui.num(l.count) + ' anime' : 'Anime') + '</select>' + ui.icon('i-chevron-down') + '</span>';
  }

  /* The field for a folder mediaman cannot use as it is, under its library. */
  function folderField(l, unseen, value) {
    var label = !unseen ? 'Its folder, as mediaman sees it'
      : l.folder ? 'mediaman can’t see this folder. Where is it here?' : 'Where is its folder, as mediaman sees it?';
    return ui.field({ name: 'at' + l.id, label: label, value: value, placeholder: EXAMPLES[l.kind], mono: true, help: 'The same folder, as set where mediaman runs.' });
  }

  function libRow(l) {
    var id = 'fs-lib-' + esc(l.id);
    return '<div class="fs-lib' + (l.on ? '' : ' is-off') + '" data-lib="' + esc(l.id) + '"><div class="fs-lib__t"><span class="fs-lib__n" id="' + id + '">' + esc(l.name) +
      '</span><span class="fs-lib__s"><span class="fs-lib__k">' + holds(l) + '</span><span class="fs-lib__f" title="' + esc(l.folder) + '">' + esc(l.folder) + '</span></span></div>' +
      '<span class="tog' + (l.on ? ' on' : '') + '" role="switch" tabindex="0" aria-checked="' + l.on + '" aria-labelledby="' + id + '"></span>' +
      (l.seen && !l.typed ? '' : '<div class="fs-lib__lost"' + (l.on ? '' : ' hidden') + '>' + folderField(l, !l.seen, l.typed || '') + '</div>') + '</div>';
  }

  /* Asks of each empty folder in turn; only a yes marks it, and nothing goes into it without. */
  function askEmpty(empty) {
    return empty.reduce(function (before, at) {
      return before.then(function () {
        return window.UIFeedback.confirm({
          title: 'This folder is empty. Is its disk connected?',
          body: [at.path + ' gets no downloads without a yes.', at.warning, 'You can also say it later, in Settings, under Quality & Files.'].filter(Boolean).join(' '),
          confirmLabel: 'Yes, it is', cancelLabel: 'No',
        }).then(function (yes) {
          if (!yes) return null;
          return MM.api.post('/api/engine/roots/' + at.id + '/connected').then(null, function (err) {
            window.UIFeedback.error(why(err, 'mediaman couldn’t use this folder.'));
          });
        });
      });
    }, Promise.resolve());
  }

  /* The question of a folder still empty, kept here until a yes. */
  function asked(at) {
    return '<div class="fs-ask">' + ui.msg('This folder is empty. Is its disk connected?', esc(at.path) + ' gets no downloads without a yes.' + (at.warning ? ' ' + esc(at.warning) : ''), 'warn') +
      '<div class="fs-acts">' + button('Yes, it is', 'secondary', ' data-yes="' + at.id + '" data-first') + '</div></div>';
  }

  function libs(body, d) {
    var other = button('Use another server', 'ghost', ' data-go="ask" data-dir="-1"');
    var again = button('Look again', 'primary', ' data-go="libs"');
    if (!d.got && !d.err) {
      return {
        html: ui.msg('Reading your libraries from Plex', '', 'now'),
        wire: function () {
          var live = body.live();
          MM.api.get('/api/setup/libraries?counts=1').then(function (got) {
            if (live()) move(body, 'libs', { got: got, was: d.was, said: d.said });
          }, function (err) {
            if (!live()) return;
            if (err.error === 'no_plex') move(body, 'ask');
            else move(body, 'libs', { err: err });
          });
        },
      };
    }
    if (d.err) return { html: ui.msg('Couldn’t read your libraries', esc(why(d.err, 'Check that Plex is running, then try again.'))), acts: again + other };
    /* What was switched and typed before the list was read again still stands. */
    var list = d.got.libraries.map(function (l) {
      var was = (d.was || []).filter(function (x) { return x.id === l.id; })[0];
      var typed = folders[d.got.server + '/' + l.id];
      return Object.assign({ typed: typed }, l, was ? { on: was.on, kind: was.kind, typed: was.typed || typed } : {});
    });
    if (!list.length) {
      return {
        title: 'Plex has no libraries yet',
        lead: 'Add one for films and one for TV in Plex, each with its folder. They show up here.',
        acts: again + other,
      };
    }

    function flip(row, l, tog, bad) {
      l.on = !l.on;
      tog.classList.toggle('on', l.on);
      tog.setAttribute('aria-checked', String(l.on));
      row.classList.toggle('is-off', !l.on);
      var lost = row.querySelector('.fs-lib__lost');
      if (lost) lost.hidden = !l.on;
      bad.textContent = '';
    }

    function rowOf(form, l) {
      return Array.prototype.filter.call(form.querySelectorAll('.fs-lib'), function (r) { return r.getAttribute('data-lib') === l.id; })[0];
    }

    function save(form, btn) {
      var on = list.filter(function (l) { return l.on; }), line = form.querySelector('[data-bad]');
      if (!on.length) {
        line.textContent = 'Turn on at least one.';
        form.querySelector('.tog').focus();
        return;
      }
      list.forEach(function (l) {
        if (form.querySelector('[name="at' + l.id + '"]')) l.typed = ui.val(form, 'at' + l.id);
      });
      for (var i = 0; i < on.length; i++) {
        var name = 'at' + on[i].id;
        if (!form.querySelector('[name="' + name + '"]')) continue;
        var at = on[i].typed;
        if (at.charAt(0) !== '/') {
          ui.refuse(form, name, at ? 'Start it with a slash, such as ' + EXAMPLES[on[i].kind] + '.' : 'Enter the folder, or turn this library off.');
          return;
        }
      }
      var live = body.live(), undo = ui.busy(btn, 'Saving…');
      line.textContent = '';
      var chosen = { libraries: on.map(function (l) { return { id: l.id, kind: l.kind, folder: l.typed || l.folder }; }) };
      reauth(function () { return MM.api.post('/api/setup/libraries', chosen); }, KEEP).then(function (got) {
        folders = {};
        /* The page reads its state again as the part is done. */
        function finish() {
          if (live()) body.done((got.server || 'Plex') + ' is connected');
          else reread(body.ctx);
        }
        if (got.empty && got.empty.length) askEmpty(got.empty).then(finish);
        else finish();
      }, function (err) {
        if (!live()) return;
        undo();
        var l = err.data && list.filter(function (x) { return x.id === err.data.at; })[0];
        if (err.error === 'no_plex') { move(body, 'ask'); return; }
        /* Plex has changed under the list, so it is read again. */
        if (err.error === 'bad_choice') { move(body, 'libs', { was: list, said: ui.say(err, 'Plex’s libraries have changed.') }); return; }
        if (!l) { line.textContent = why(err, 'mediaman couldn’t save your libraries.'); return; }
        var name = 'at' + l.id;
        if (!form.querySelector('[name="' + name + '"]')) {
          var holder = MM.dom.el('div', 'fs-lib__lost');
          holder.innerHTML = folderField(l, err.error === 'not_a_folder', l.folder);
          rowOf(form, l).appendChild(holder);
        }
        ui.refuse(form, name, ui.say(err, 'mediaman can’t use this folder.'));
      });
    }

    return {
      lead: '<span data-takes>' + esc(takes(list)) + '</span>',
      html: (d.got.other_server ? ui.msg('This is another Plex server', 'Saving forgets the old one’s ticks, folders and cleanup limits.', 'warn') : '') +
        (body.ctx.state.asks || []).map(asked).join('') + '<div class="fs-list">' + list.map(libRow).join('') + '</div><p class="fs-bad" role="alert" data-bad>' + esc(d.said) + '</p>',
      acts: button(body.ctx.state.plex.state === 'ok' ? 'Save' : 'Use these', 'primary') + other,
      wire: function (form) {
        var bad = form.querySelector('[data-bad]'), lead = form.querySelector('[data-takes]');
        form.querySelectorAll('[data-yes]').forEach(function (yes) {
          yes.addEventListener('click', function () {
            var live = body.live(), undo = ui.busy(yes, 'Saving…');
            MM.api.post('/api/engine/roots/' + yes.getAttribute('data-yes') + '/connected').then(function () {
              window.UIFeedback.success('mediaman uses that folder now.');
              return reread(body.ctx).then(function () { if (live()) move(body, 'libs', { got: d.got, was: list }); });
            }, function (err) {
              if (!live()) return;
              undo();
              bad.textContent = why(err, 'mediaman couldn’t use this folder.');
            });
          });
        });
        form.addEventListener('input', function (e) {
          var name = e.target.getAttribute('name') || '';
          if (name.indexOf('at') === 0) folders[d.got.server + '/' + name.slice(2)] = e.target.value.trim();
        });
        form.querySelectorAll('.fs-lib').forEach(function (row) {
          var l = list.filter(function (x) { return x.id === row.getAttribute('data-lib'); })[0];
          var tog = row.querySelector('.tog'), kind = row.querySelector('select');
          function turn() {
            flip(row, l, tog, bad);
            ui.text(lead, takes(list));
          }
          tog.addEventListener('click', turn);
          tog.addEventListener('keydown', function (e) {
            if (e.key !== ' ' && e.key !== 'Enter') return;
            e.preventDefault();
            turn();
          });
          if (kind) {
            kind.addEventListener('change', function () {
              l.kind = kind.value;
              ui.text(lead, takes(list));
            });
          }
        });
      },
      submit: save,
    };
  }

  MM.setup.part('plex', {
    start: function (ctx) { return ctx.state.plex.state === 'none' ? 'ask' : 'libs'; },
    stages: { ask: ask, wait: wait, servers: servers, hand: hand, libs: libs },
  });
})();
