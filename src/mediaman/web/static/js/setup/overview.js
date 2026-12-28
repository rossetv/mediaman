/**
 * setup/overview.js — Settings' Overview: what is left to connect and what can wait, each a row
 * that opens in place. The parts are the setup page's own; email, the web address
 * and the permission to delete are Overview's alone.
 *
 *   MM.setup.overview.answer(parts, state) → [tone, words]: how setup stands ('ok', 'warn',
 *     'off', or 'checking' while Plex, TMDB or NZBGet is asked)
 *   MM.setup.overview.mount(box)   draws into *box*; done at load for [data-ov-setup]
 *
 * It tells Overview's card (settings/overview.js) that answer, and its rows of Plex and TMDB.
 * The address settings/overview/<row> opens that row, or leads to its home once it has none;
 * Plex's always has one, the way to sign in again or use another server.
 *
 * Requires: settings/integrations.js, setup/state.js, setup/ui.js, the parts, core/reauth.js, ui-feedback.js.
 */
(function () {
  'use strict';

  var MM = window.MM, setup = MM.setup, ui = setup.ui, esc = ui.esc, el = MM.dom.el;
  var ORDER = ['plex', 'tmdb', 'library', 'nzbget', 'indexer', 'email', 'address', 'delete'];
  var CARDS = [['left', 'Before you can download'], ['more', 'When you like']];
  /* Where the settings of a row no longer shown are. */
  var HOMES = { tmdb: 'connections/tmdb', library: 'libraries', nzbget: 'downloading', indexer: 'downloading', email: 'email', address: 'connections', delete: 'cleanup' };
  var SECTIONS = { '#intg-plex': 'Connections', '#intg-tmdb': 'Connections', '#setg-connections': 'Connections', '#setg-downloading': 'Downloading', '#setg-libraries': 'Libraries' };
  var ACT = { plex: 'Connect', tmdb: 'Connect', library: 'Open', nzbget: 'Connect', indexer: 'Add', email: 'Set up', address: 'Set up', delete: 'Show how' };
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';
  var MINUTE_MS = 60000;
  var UNCHECKED = 'Couldn’t check just now.';

  /* All that is wrong or still asked, worst first, each as [tone, words, what it is about]. */
  function findings(parts, s) {
    function bad(name) { return parts[name] && parts[name].state === 'bad'; }
    function asked(name) { return parts[name] && parts[name].state === 'now'; }
    var out = [];
    function say(tone, words, about) { out.push([tone, words, about]); }
    if (bad('plex')) say('warn', parts.plex.refused ? 'Plex refused the token, so nothing plays' : 'Plex isn’t answering, so nothing plays', 'plex');
    if (bad('nzbget')) say('warn', 'Downloads wait: ' + parts.nzbget.line, 'nzbget');
    if (bad('indexer')) say('warn', 'Nothing can be found: ' + parts.indexer.line, 'indexer');
    if (s.mode === 'off' || parts.missing.length) {
      say('off', parts.missing.indexOf('plex') > -1 ? 'Not ready yet' : 'You can watch what you have, but not download yet', 'missing');
    }
    if (bad('tmdb')) say('warn', parts.tmdb.line, 'tmdb');
    ['plex', 'tmdb'].forEach(function (name) { if (parts[name].unchecked) say('warn', parts[name].line, name); });
    if (asked('plex')) say('checking', 'Checking Plex…', 'plex');
    if (asked('tmdb')) say('checking', 'Checking TMDB…', 'tmdb');
    if (bad('library')) say('warn', parts.library.fix || 'None of your library could be taken in', 'library');
    if (asked('nzbget')) say('checking', 'Checking NZBGet…', 'nzbget');
    return out;
  }

  function answer(parts, s) {
    var first = findings(parts, s)[0];
    return first ? [first[0], first[1]] : ['ok', 'Ready. Ask for anything.'];
  }

  /* The findings as Overview's card takes them. */
  function itemsOf(found, parts, s) {
    /* What is missing goes unsaid where each missing part already says what is wrong with it. */
    var told = found.filter(function (f) { return f[0] === 'warn'; }).map(function (f) { return f[2]; });
    var covered = s.mode !== 'off' && parts.missing.every(function (n) { return told.indexOf(n) > -1; });
    return found.filter(function (f) { return !(covered && f[2] === 'missing'); }).map(function (f) {
      var tone = f[0], about = f[2];
      if (tone === 'checking') return { tone: tone, title: f[1] };
      var at = about === 'missing' ? parts.missing[0] : about;
      var to = !at ? '#setg-connections' : at === 'plex' || at === 'tmdb' ? '#intg-' + at
        : at === 'library' ? '#setg-libraries' : '#setg-downloading';
      var item = { tone: tone, title: f[1], to: to, bad: ['plex', 'nzbget', 'indexer'].indexOf(about) > -1 };
      /* What is still to be connected has its row under the card. */
      if (tone !== 'off') item.acts = [{ label: 'Open ' + SECTIONS[to], href: to, primary: true }];
      return item;
    });
  }

  /* What Overview alone has a row for: [title, line, the card or null]. */
  var OWN = {
    email: function (s) {
      return ['Email', s.email ? 'From ' + s.email : 'The weekly email, and word that a download is ready', s.email ? 'on' : 'more'];
    },
    address: function (s) { return ['Web address', 'So links in emails open', s.address ? null : 'more']; },
    delete: function (s) {
      return ['Permission to delete', 'Needed to free space and swap in better files', s.delete.state === 'ok' ? null : 'more'];
    },
  };

  function place(name, parts, s) {
    if (OWN[name]) return (s.hidden || []).indexOf(name) > -1 ? null : OWN[name](s)[2];
    if (name === 'library') {
      var lib = s.library;
      if (parts.library.state === 'bad') return 'left';
      /* Never answered and past answering: there is nothing to press. */
      if (lib.state === 'ask' && !lib.open) return null;
      /* Brought in and nothing left to do with it: no row only says so. */
      if (parts.library.quiet) return null;
      /* The server still allows a reading where the last left files out or brought nothing in. */
      var again = lib.unfound || (lib.state === 'plex' && lib.held === false);
      return lib.state === 'reading' || lib.state === 'ask' || lib.unread || again ? 'more' : 'on';
    }
    if (!parts[name]) return null;
    return parts.missing.indexOf(name) > -1 ? 'left' : 'on';
  }

  /* ── Overview's own parts ── */

  function button(words, look, attr) {
    return '<button type="' + (attr ? 'button' : 'submit') + '" class="btn btn--' + look + ' btn--lg"' + (attr ? ' ' + attr : '') + '>' + words + '</button>';
  }

  function notNeeded() { return button('I don’t need this', 'ghost', 'data-hide'); }

  function wireHide(body, form) {
    var btn = form.querySelector('[data-hide]');
    if (btn) btn.addEventListener('click', function () { body.ctx.hide(body.name); });
  }

  setup.part('email', {
    start: function () { return 'ask'; },
    stages: {
      /* The three providers and their check are Integrations' email card. */
      ask: function (body) {
        var from = body.ctx.state.email;
        return {
          lead: from ? 'The weekly email, and word that a download is ready, are sent from <b>' + esc(from) + '</b>.'
            : 'mediaman sends the weekly email, and word that a download is ready. It needs Mailgun, Amazon SES or a mail server.',
          acts: '<a class="btn btn--primary btn--lg" href="#intg-email">' + (from ? 'Change' : 'Set up email') + '</a>' + (from ? '' : notNeeded()),
          wire: function (form) { wireHide(body, form); },
        };
      },
    },
  });

  setup.part('address', {
    start: function () { return 'ask'; },
    stages: {
      ask: function (body) {
        var forget;
        return {
          lead: 'Links in emails open here.',
          html: ui.field({ name: 'url', label: 'Web address', value: body.ctx.state.address || '', placeholder: 'http://192.168.1.20:8282', inputmode: 'url', help: 'The address people open mediaman at.' }) +
            '<p class="fs-bad" role="alert"></p>',
          acts: button('Save', 'primary') + notNeeded(),
          wire: function (form) {
            forget = ui.draft(form, 'address');
            wireHide(body, form);
          },
          submit: function (form, btn) {
            if (btn.disabled) return;
            var typed = ui.val(form, 'url');
            if (!/^https?:\/\/[^\s/?#]+/i.test(typed)) { ui.refuse(form, 'url', 'Start it with http:// or https://.'); return; }
            var live = body.live(), undo = ui.busy(btn, 'Saving…');
            form.querySelector('.fs-bad').textContent = '';
            MM.reauth.run(function () { return MM.api.put('/api/settings', { base_url: typed }); }, { what: 'save the web address' }).then(function () {
              forget();
              if (live()) body.done('Web address saved');
            }, function (err) {
              if (!live()) return;
              undo();
              if (!err || err.error !== 'reauth_cancelled') form.querySelector('.fs-bad').textContent = MM.api.messageOf(err, NO_ANSWER);
            });
          },
        };
      },
    },
  });

  setup.part('delete', {
    start: function () { return 'show'; },
    stages: {
      show: function (body) {
        var d = body.ctx.state.delete;
        var lead = d.state === 'cannot' ? 'A library’s folder is one mediaman may not delete from. Put its files in a folder of their own.'
          : d.line ? 'Where mediaman runs, add this line and restart it.'
            : 'Once a library has a folder, the line to add shows here.';
        return {
          lead: lead,
          html: d.line ? ui.copy(d.line, 'Copy the line') : '',
          acts: notNeeded(),
          wire: function (form) { wireHide(body, form); },
        };
      },
    },
  });

  /* ── Cleanup's "Permission to delete" ── */

  function named(folders) {
    return folders.length > 1 ? folders.slice(0, -1).join(', ') + ' and ' + folders[folders.length - 1] : folders[0];
  }

  /* The sentence for *d*, or '' where the one on show says more than can be said here. */
  function mayDelete(d, now) {
    if (d.state === 'cannot') return 'A library’s folder is one mediaman may not delete from. Put its files in a folder of their own.';
    if (d.state === 'some') return 'mediaman may not delete in every library’s folder yet.';
    if (d.state !== 'ok') {
      return d.line ? 'mediaman may not delete in your libraries’ folders yet.' : 'Once a library has a folder, the line to add shows here.';
    }
    var disks = MM.settings && MM.settings.disks, data = disks && disks.data && disks.data();
    var folders = data && data.storage.configured
      ? data.storage.disks.reduce(function (all, disk) { return all.concat(disk.folders || []); }, []) : [];
    if (folders.length) return 'mediaman may delete in ' + named(folders) + '.';
    return now.indexOf('mediaman may delete in ') === 0 ? '' : 'mediaman may delete in your libraries’ folders.';
  }

  /* The card is served with the page: it follows what is read since, and stays open if it is. */
  function paintPermission(d) {
    var card = document.querySelector('.perm-row');
    if (!card) return;
    var sub = card.querySelector('.setg-row-sub'), words = mayDelete(d, sub.textContent);
    if (words && sub.textContent !== words) sub.textContent = words;
    var press = card.querySelector('[data-perm-how]'), how = card.querySelector('.perm-how');
    if (!d.line) {
      if (press) press.remove();
      if (how) how.remove();
      return;
    }
    if (!press) {
      press = el('button', 'btn-test', 'Show how', { type: 'button', 'data-perm-how': '', 'aria-expanded': 'false', 'aria-controls': 'perm-how' });
      card.querySelector('.setg-row').lastElementChild.appendChild(press);
    }
    if (!how) {
      how = el('div', 'perm-how', null, { id: 'perm-how' });
      how.hidden = true;
      card.querySelector('.setg-card-bd').appendChild(how);
    }
    var copy = how.querySelector('[data-copy]');
    if (!copy || copy.getAttribute('data-copy') !== d.line) {
      how.innerHTML = '<p>Where mediaman runs, add this line and restart it.</p>' + ui.copy(d.line, 'Copy the line');
    }
  }

  /* ── The rows ── */

  function mount(box) {
    var ctx = setup.context('overview');
    var rows = {}, cards = {}, open = null, wanted = null;
    var well = box.hasAttribute('data-downloads-well');
    /* Where each row has stood since the section was come to, and whether it has been left since. */
    var stood = {}, gone = false;

    var overview = function () { return (MM.settings && MM.settings.overview) || null; };
    function cardSays(items, about) { if (overview()) overview().say('answer', items, about); }
    function sayLost() {
      cardSays([{ tone: 'warn', title: UNCHECKED, acts: [{ label: 'Try again', press: function () { read(); }, primary: true }] }], { lost: true });
      if (ctx.state || !overview()) return;
      ['plex', 'tmdb'].forEach(function (name) { overview().running(name, { sub: 'Couldn’t check just now', tone: 'off' }); });
    }
    CARDS.forEach(function (c) {
      var card = el('section', 'setg-card ov-rows', null, { 'data-card': c[0] });
      card.innerHTML = '<h3 class="ov-rows__t">' + c[1] + '</h3><div data-rows></div>';
      card.hidden = true;
      cards[c[0]] = card;
      box.appendChild(card);
    });
    var off = el('div', 'fs-item');
    off.innerHTML = '<div class="fs-item__hd">' + ui.tile('off') + '<span class="fs-item__t"><span class="fs-item__n">Downloading is switched off</span>' +
      '<span class="fs-item__s">Where mediaman runs, take out MEDIAMAN_ENGINE and restart it.</span></span></div>';

    /* The page's own tests of the services and this list's reads of Plex and TMDB are one: what
       either hears, the other shows. */
    var integrations = (MM.settings && MM.settings.integrations) || null;
    var told = {};
    function plexRead(answer) {
      if (answer.ok) return { server: answer.name, libraries: answer.libraries || [], days: answer.days };
      return { error: /^auth_failed/.test(answer.error) ? 'plex_refused' : 'plex_unread', message: answer.message, days: answer.days };
    }
    function tell(service, read) {
      if (!integrations || !read || told[service] === read || read.unchecked) return;
      told[service] = read;
      if (service === 'tmdb') integrations.answered('tmdb', read);
      else if (!read.error) integrations.answered('plex', { ok: true });
      else if (/^plex_/.test(read.error)) {
        integrations.answered('plex', { ok: false, error: read.error === 'plex_refused' ? 'auth_failed' : read.error, message: read.message });
      }
    }

    function shut() {
      if (open) rows[open].shut();
      open = null;
    }

    function show(name) {
      if (open !== name) {
        shut();
        open = name;
        rows[name].open(ctx);
      }
      rows[name].look();
    }

    /* Downloading as it came with the page, with NZBGet yet to answer. */
    function unanswered() { return !!(ctx.downloading && ctx.downloading.checking) && !ctx.lost; }

    function draw() {
      tell('tmdb', ctx.tmdb);
      tell('plex', ctx.libraries);
      var s = ctx.state, lost = !!ctx.lost, downloading = ctx.downloading;
      /* Until NZBGet has answered, it is shown as it last was, where all was well. */
      if (well && !lost && downloading && downloading.checking) downloading = Object.assign({}, downloading, { checking: false });
      /* Past asking: nothing says it is being checked, and what NZBGet was only last heard to fail
         at is not claimed. */
      if (lost && downloading && downloading.checking) {
        /* One switched off or not connected was never to be asked. */
        var unasked = !downloading.nzbget || downloading.nzbget.enabled === false;
        downloading = Object.assign({}, downloading, {
          checking: false,
          problems: (downloading.problems || []).filter(function (p) { return unasked || p.about !== 'nzbget'; }),
        });
      }
      var parts = setup.partsOf(s, downloading, ctx.job,
        { libraries: ctx.libraries || (lost ? {} : null), tmdb: ctx.tmdb || (lost ? {} : null), busy: ctx.busy });
      /* Until setup is finished the card says what waits for it, and nothing of the rest. */
      var unfinished = !s.finished;
      if (overview()) {
        overview().say('setup', unfinished ? [overview().setupItem()] : []);
        ['plex', 'tmdb'].forEach(function (name) {
          var p = parts[name], none = p.state === '' && !p.ok;
          overview().running(name, {
            sub: !none ? p.line : name === 'tmdb' ? 'TMDB is not set up' : s.plex.state === 'none' ? 'Plex is not set up' : p.line,
            setUp: none,
            tone: p.state === 'ok' && !lost ? 'ok' : p.state === 'bad' ? 'warn' : 'off',
          });
        });
      }
      if (lost) sayLost();
      else {
        var found = findings(parts, s);
        cardSays(unfinished ? [] : itemsOf(found, parts, s), { abouts: found.map(function (f) { return f[2]; }), unfinished: unfinished });
      }
      /* Setup finished: what is left to do stands under what runs, in the page's order as on screen. */
      var at = document.activeElement, extras = document.querySelector('.ov-extras');
      var held = box.contains(at), heldBelow = !!extras && extras.contains(at);
      var run = document.getElementById('ov-status');
      if (s.finished && run && run.nextElementSibling !== box) {
        run.after(box);
        if (extras) box.after(extras);
        if (heldBelow) at.focus({ preventScroll: true });
      }
      if (s.delete) paintPermission(s.delete);
      readAgain(lost || ORDER.some(function (name) { return parts[name] && (parts[name].state === 'bad' || parts[name].mark === 'bad' || parts[name].unchecked); }));
      var lists = { left: s.mode === 'off' ? [off] : [], more: [] };
      ORDER.forEach(function (name) {
        var where = place(name, parts, s);
        /* A fault learned or passed now is said where the row stands: a card coming in above, or
           going, would move what is being read. */
        if (where && stood[name] && name !== open && (where === 'left' || stood[name] === 'left')) where = stood[name];
        /* What is connected has no row, but for Plex asked for by address, the library being read,
           or one open while it was connected. */
        if (where === 'on') {
          if ((name === 'plex' && wanted === name) || (name === 'library' && parts.library.state === 'now')) where = 'more';
          else where = name === open ? stood[name] : null;
        }
        if (where) stood[name] = where;
        if (!where) {
          if (rows[name]) {
            if (open === name) shut();
            rows[name].el.remove();
          }
          return;
        }
        var row = rows[name] = rows[name] || new setup.Row({
          name: name, level: 4,
          onPress: function () {
            if (open === name) shut();
            else if (name === 'nzbget' && unanswered()) wanted = name;
            else show(name);
          },
        });
        var own = OWN[name] && OWN[name](s);
        var p = own ? { title: own[0], line: own[1], state: '' } : parts[name];
        if (p.mark) p = Object.assign({}, p, { state: p.mark, line: p.warns || p.line });
        /* With nothing checked, nothing is ticked. */
        row.set({ title: p.title, line: p.line, state: lost && p.state === 'ok' ? 'wait' : p.state, bad: p.state === 'bad',
          act: p.state ? null : ACT[name] });
        lists[where].push(row.el);
      });
      CARDS.forEach(function (c) {
        var card = cards[c[0]], into = card.querySelector('[data-rows]');
        lists[c[0]].forEach(function (node, i) {
          /* Moved only where it is out of place: a move takes the keyboard out of an open row. */
          if (into.children[i] !== node) into.insertBefore(node, into.children[i] || null);
        });
        card.hidden = !lists[c[0]].length;
      });
      /* A row moved to another card lets go of the keyboard, and one that went takes it along. */
      if (held) {
        var back = box.contains(at) ? at : box.querySelector('[data-card]:not([hidden]) button.fs-item__hd');
        /* With no row left, the card over the list: it stays while what it holds is drawn anew. */
        if (!back && (back = document.getElementById('ov-now'))) back.setAttribute('tabindex', '-1');
        if (back) back.focus({ preventScroll: true });
      }
      /* What downloading says leaves out what the answer says. */
      if (MM.settings && MM.settings.downloadingSummary) MM.settings.downloadingSummary.paint();
      arrive(parts);
    }

    /* The row the address names: opened while it is shown, else stepped on to where its settings are. */
    function arrive(parts) {
      if (!wanted || ORDER.indexOf(wanted) < 0 || (wanted === 'nzbget' && unanswered())) return;
      var name = wanted;
      if (rows[name] && rows[name].el.parentNode) {
        wanted = null;
        show(name);
        rows[name].hd.focus({ preventScroll: true });
      } else if (!(parts[name] && parts[name].state === 'now')) {
        wanted = null;
        if (!MM.you || !MM.you.shown('settings')) return;
        var home = HOMES[name] === 'downloading' && !document.querySelector('.stx-link[data-sec="downloading"]') ? 'overview' : HOMES[name];
        setTimeout(function () { MM.you.go('settings/' + home, { replace: true }); }, 0);
      }
    }

    /* While something fails and the list is looked at, it is read again each minute, so that a
       fault goes by itself. Out of sight, the next look reads it. */
    var again = null;
    function readAgain(failing) {
      if (!failing) {
        clearTimeout(again);
        again = null;
      } else if (!again) {
        again = setTimeout(MM.api.poll(function () {
          again = null;
          if (document.hidden || gone) return;
          /* The line of Downloading in the list of sections is of the same read. */
          var downloading = MM.settings && MM.settings.downloading;
          if (downloading && downloading.reload) downloading.reload();
          read();
        }), MINUTE_MS);
      }
    }

    /* *away*: the person has been somewhere else, as in NZBGet's own settings. */
    function read(away) {
      /* Back from mending it elsewhere: a row may leave the things left to do. */
      if (away) Object.keys(stood).forEach(function (name) { if (stood[name] === 'left') delete stood[name]; });
      (away ? ctx.back() : ctx.reload()).catch(function () {
        if (ctx.state) return;
        sayLost();
      });
    }

    function hide(name, put) {
      var list = (ctx.state.hidden || []).filter(function (n) { return n !== name; });
      if (put) list.push(name);
      return MM.api.put('/api/settings', { overview_hidden: list }).then(ctx.reload).then(function () {
        /* The pressed button went with its row, or with the toast: the keyboard goes to Undo,
           and from there to the row that came back. */
        if (!put) {
          if (rows[name]) rows[name].hd.focus({ preventScroll: true });
          return;
        }
        var told = window.UIFeedback.toast('Taken off the list', { action: { label: 'Undo', onClick: function () { return hide(name, false); } } });
        var undo = told && told.querySelector('.ui-toast__action');
        if (undo) undo.focus({ preventScroll: true });
      }, function (err) { window.UIFeedback.error(MM.api.messageOf(err, NO_ANSWER)); });
    }

    ctx.hide = function (name) {
      shut();
      hide(name, true);
    };
    ctx.show = function (name) {
      if (!rows[name]) return;
      show(name);
      rows[name].hd.focus({ preventScroll: true });
    };
    ctx.done = function (name, note) {
      if (open === name) {
        shut();
        /* A button held off meanwhile leaves the keyboard on nothing, and one that Safari gave no
           focus when clicked leaves it on the pane: it goes to the row that was open. */
        var at = document.activeElement;
        if (!at || at.contains(box)) rows[name].hd.focus({ preventScroll: true });
      }
      if (note) window.UIFeedback.toast(note, { variant: 'success' });
      /* What the person has just done may move any row. */
      stood = {};
      read();
    };
    ctx.on(draw);
    /* Drawn at once from what came with the page, so that the reads below push nothing down.
       Without what is known of downloading there is nothing sure to draw of it. */
    var sent = box.getAttribute('data-state');
    if (sent) {
      var state = JSON.parse(sent);
      var known = (MM.settings && MM.settings.downloading && MM.settings.downloading.known) || null;
      if (known || state.mode === 'off') {
        ctx.state = state;
        ctx.downloading = known;
        var kept = integrations ? integrations.kept() : {};
        if (kept.plex) ctx.libraries = told.plex = plexRead(kept.plex);
        if (kept.tmdb) ctx.tmdb = told.tmdb = kept.tmdb;
        draw();
      }
    }

    document.addEventListener('mm:service-answered', function (e) {
      var service = e.detail.service, answer = e.detail.answer;
      // Neither says how the service is.
      if (!ctx.state || answer.status === 429 || answer.error === 'network_error') return;
      if (service === 'tmdb') {
        ctx.tmdb = told.tmdb = answer.ok ? { ok: true } : { ok: false, error: answer.error, message: answer.message };
        draw();
      } else if (service === 'plex' && !answer.ok) {
        ctx.libraries = told.plex = plexRead(answer);
        draw();
      } else if (service === 'plex' && (!ctx.libraries || ctx.libraries.error || ctx.libraries.unchecked)) read();
    });
    document.addEventListener('mm:you-shown', function (e) {
      var d = e.detail || {};
      if (d.group !== 'settings') return;
      var at = String(d.view).split('/');
      if (at[1] && at[1] !== 'overview') {
        gone = true;
        wanted = null;
        /* Cleanup's card says what the state says: a folder may have been saved since. */
        if (at[1] === 'cleanup') read();
        return;
      }
      wanted = at[2] || null;
      /* Come to again, everything stands where it now belongs. */
      if (gone && ctx.state) {
        gone = false;
        stood = {};
        draw();
      }
      /* What was connected in another section shows on coming back. */
      read();
    });
    document.addEventListener('mm:you-hidden', function (e) {
      if (!e.detail || e.detail.group !== 'settings') return;
      gone = true;
      wanted = null;
    });
    document.addEventListener('visibilitychange', function () { if (!document.hidden) read(true); });
    /* The folders the card names are the disks'. */
    document.addEventListener('mm:disks-read', function () {
      if (ctx.state && ctx.state.delete) paintPermission(ctx.state.delete);
    });
    /* Left, Overview still says in the list how things stand, by what is read elsewhere. */
    document.addEventListener('mm:downloading-read', function () {
      var downloading = MM.settings && MM.settings.downloading;
      if (!gone || !ctx.state || !downloading || !downloading.data) return;
      ctx.downloading = downloading.data;
      draw();
    });
  }

  setup.overview = { answer: answer, mount: mount };
  var box = document.querySelector('[data-ov-setup]');
  if (box) mount(box);
})();
