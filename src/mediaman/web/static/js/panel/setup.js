/* Finish setting up: what is left to connect, what is connected and fails and what can wait, each a
   row that opens in place.
   The parts are the first-visit page's own; email, the web address and the permission to delete
   are this page's alone. settings/setup/<row> opens that row, or leads to where its settings are
   once it has none; Plex's always has one, the way to sign in again or use another server.

   Needs setup/{state,ui,plex,tmdb,library,nzbget,indexer}.js, settings/downloading/{words,connect}.js,
   core/reauth.js, panel/save.js and panel/parts.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var setup = MM.setup;
  var ui = setup.ui;
  var esc = ui.esc;
  var el = MM.dom.el;

  var ORDER = ['plex', 'tmdb', 'library', 'nzbget', 'indexer', 'email', 'address', 'delete'];
  var GROUPS = [['left', 'Before you can download'], ['mend', 'Needs attention'], ['more', 'When you like']];
  function faulted(group) { return group === 'left' || group === 'mend'; }
  /* Where the settings of a row no longer shown are. */
  var HOMES = {
    tmdb: 'settings/connections/tmdb', library: 'settings/libraries', nzbget: 'downloads/nzbget',
    indexer: 'downloads', email: 'settings/email', address: 'settings/connections', delete: 'storage',
  };
  var ACT = { plex: 'Connect', tmdb: 'Connect', library: 'Open', nzbget: 'Connect', indexer: 'Add', email: 'Set up', address: 'Set up', delete: 'Show how' };
  var MINUTE_MS = 60000;

  MM.save.keys('setup', ['overview_hidden', 'base_url']);

  /* ── The rows that are this page's alone: [title, line, the group or null] ── */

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
    if (parts.missing.indexOf(name) < 0) return 'on';
    return parts[name].state === 'bad' && saved(name, s) ? 'mend' : 'left';
  }

  /* One that is saved and fails is no step left to set up: the number on Settings' front counts
     what is saved (panes/setup.py), and asks no service. Plex saved whole is never missing. */
  function saved(name, s) {
    if (name === 'tmdb') return s.tmdb;
    var gap = { nzbget: 'client', indexer: 'indexer' }[name];
    return !!gap && !s.progress.missing.some(function (g) { return g.indexOf(gap) === 0; });
  }

  function button(words, look, attr) {
    return '<button type="' + (attr ? 'button' : 'submit') + '" class="btn btn--' + look + ' btn--lg"' + (attr ? ' ' + attr : '') + '>' + words + '</button>';
  }

  function notNeeded() { return button('I don’t need this', 'ghost', 'data-hide'); }

  function wireHide(body, form) {
    var btn = form.querySelector('[data-hide]');
    if (btn) btn.addEventListener('click', function () {
      if (btn.getAttribute('aria-disabled') !== 'true') body.ctx.hide(body.name);
    });
  }

  setup.part('email', {
    start: function () { return 'ask'; },
    stages: {
      ask: function (body) {
        var from = body.ctx.state.email;
        return {
          lead: from ? 'The weekly email, and word that a download is ready, are sent from <b>' + esc(from) + '</b>.'
            : 'mediaman sends the weekly email, and word that a download is ready. It needs Mailgun, Amazon SES or a mail server.',
          acts: '<a class="btn btn--primary btn--lg" href="/?you=settings/email" data-you-go="settings/email">' + (from ? 'Change' : 'Set up email') + '</a>' + (from ? '' : notNeeded()),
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
          html: ui.field({ name: 'url', label: 'Web address', value: body.ctx.state.address || '', placeholder: 'https://mediaman.example.com', inputmode: 'url', help: 'The address people open mediaman at.' }),
          acts: button('Save', 'primary') + notNeeded(),
          wire: function (form) {
            forget = ui.draft(form, 'address');
            wireHide(body, form);
          },
          submit: function (form, btn) {
            if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return;
            var typed = ui.val(form, 'url');
            if (!/^https?:\/\/[^\s/?#]+/i.test(typed)) { ui.refuse(form, 'url', 'Start it with http:// or https://.'); return; }
            var live = body.live(), undo = ui.busy(btn, 'Saving…');
            MM.save.put({ base_url: typed }, { said: 'Web address saved' }).then(function (result) {
              if (!live()) return;
              if (!result.saved) return undo();
              forget();
              body.done();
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

  /* ── The page ── */

  function mount(box) {
    var ctx = setup.context('overview');
    var rows = {}, groups = {}, open = null, wanted = null, shown = false;
    /* Where each row has stood since the page was come to. */
    var stood = {}, gone = false;

    var lead = el('div', 'gl-lead', null, { role: 'status' });
    var waiting = el('div');
    box.append(waiting, lead);
    GROUPS.forEach(function (g) {
      var into = el('div', 'yo-group su-rows', null, { 'data-card': g[0] });
      var head = el('h3', 'yo-group__head', g[1]);
      head.hidden = into.hidden = true;
      groups[g[0]] = { head: head, into: into };
      box.append(head, into);
    });
    var extras = el('div', 'yo-group', null, { 'data-extras': '' });
    extras.hidden = true;
    box.appendChild(extras);
    var off = el('div', 'fs-item');
    off.innerHTML = '<div class="fs-item__hd">' + ui.tile('off') + '<span class="fs-item__t"><span class="fs-item__n">Downloading is switched off</span>' +
      '<span class="fs-item__s">Where mediaman runs, take out MEDIAMAN_ENGINE and restart it.</span></span></div>';

    function say(title, tryAgain) {
      lead.textContent = '';
      lead.hidden = !title;
      if (!title) return;
      lead.appendChild(el('h3', '', title));
      if (tryAgain) {
        var again = el('button', 'gl-btn gl-btn--main', 'Try again', { type: 'button' });
        again.addEventListener('click', function () { read(); });
        lead.appendChild(again);
      }
    }

    var none = false; // no row is left

    // Said alone: under it, the prompts would read as more to do.
    function headline() {
      if (!ctx.state) return;
      if (ctx.lost) say('Couldn’t check just now.', true);
      else say(none && extras.hidden ? 'Everything is set up' : '');
    }

    /* What a part's buttons and fields do, mediaman not answering puts out of use. */
    function mark() {
      MM.dom.qa('.fs-body button:not([data-go]):not([data-copy]):not(.pwd-eye), .fs-body input', box).forEach(function (b) {
        b.setAttribute('data-changes', '');
      });
    }
    if (window.MutationObserver) new window.MutationObserver(mark).observe(box, { childList: true, subtree: true });

    function shut() {
      if (open) rows[open].shut();
      open = null;
    }

    function show(name) {
      if (open !== name) {
        shut();
        open = name;
        rows[name].open(ctx);
        mark();
      }
      rows[name].look();
    }

    /* Downloading as it came, with NZBGet yet to answer. */
    function unanswered() { return !!(ctx.downloading && ctx.downloading.checking) && !ctx.lost; }

    function setupNote(s) {
      waiting.textContent = '';
      if (s.finished) return;
      waiting.appendChild(MM.parts.note({
        title: 'Nothing is searched for yet',
        text: 'Setup isn’t finished, so mediaman looks for nothing and deletes nothing by itself. A download you ask for still starts.',
        action: { label: 'Finish setup', href: '/setup' },
      }));
    }

    function draw() {
      var s = ctx.state, lost = !!ctx.lost, downloading = ctx.downloading;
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
      setupNote(s);
      readAgain(lost || ORDER.some(function (name) { return parts[name] && (parts[name].state === 'bad' || parts[name].mark === 'bad' || parts[name].unchecked); }));
      var lists = { left: s.mode === 'off' ? [off] : [], mend: [], more: [] };
      var held = box.contains(D.activeElement), at = D.activeElement;
      ORDER.forEach(function (name) {
        var where = place(name, parts, s);
        /* A fault learned or passed now is said where the row stands: a group coming in above, or
           going, would move what is being read. */
        if (where && stood[name] && name !== open && (faulted(where) || faulted(stood[name]))) where = stood[name];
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
      var any = false;
      GROUPS.forEach(function (g) {
        var group = groups[g[0]], into = group.into;
        lists[g[0]].forEach(function (node, i) {
          /* Moved only where it is out of place: a move takes the keyboard out of an open row. */
          if (into.children[i] !== node) into.insertBefore(node, into.children[i] || null);
        });
        group.head.hidden = into.hidden = !lists[g[0]].length;
        any = any || !!lists[g[0]].length;
      });
      none = !any;
      headline();
      /* A row that moved or went takes the keyboard along. */
      if (held) {
        var back = box.contains(at) ? at : MM.dom.q('button.fs-item__hd', box);
        if (back) back.focus({ preventScroll: true });
      }
      mark();
      arrive(parts);
    }

    /* The row the address names: opened while it is shown, else stepped on to where its settings are. */
    function arrive(parts) {
      if (!wanted || (wanted === 'nzbget' && unanswered())) return;
      var name = wanted;
      if (rows[name] && rows[name].el.parentNode) {
        wanted = null;
        show(name);
        rows[name].hd.focus({ preventScroll: true });
      } else if (!(parts[name] && parts[name].state === 'now')) {
        wanted = null;
        if (!shown || !HOMES[name]) return;
        if ((name === 'nzbget' || name === 'indexer') && ctx.state.mode === 'off') return;
        setTimeout(function () { MM.you.go(HOMES[name], { replace: true }); }, 0);
      }
    }

    /* While something fails and the page is looked at, it is read again each minute, so that a
       fault goes by itself. Out of sight, the next look reads it. */
    var again = null;
    function readAgain(failing) {
      if (!failing) {
        clearTimeout(again);
        again = null;
      } else if (!again) {
        again = setTimeout(MM.api.poll(function () {
          again = null;
          if (D.hidden || !shown) return;
          read();
        }), MINUTE_MS);
      }
    }

    /* The library folders and automatic eviction, where they are not on yet. */
    function paintExtras() {
      return MM.save.values().then(function (values) {
        var paths = values.disk_thresholds || {};
        var folders = Object.keys(paths).some(function (id) { return paths[id] && String(paths[id].path || '').trim(); });
        var evicting = String(values.eviction_mode).replace(/"/g, '').trim().toLowerCase() === 'on';
        var want = [
          !folders && ['i-folder-tree', 'Library folders', 'Lets mediaman see how full each disk is.', 'settings/libraries', 'Add'],
          !evicting && ['i-trash-can', 'Automatic eviction', 'Makes room on a full disk by evicting what nobody watches.', 'storage', 'Turn on'],
        ].filter(Boolean);
        extras.textContent = '';
        want.forEach(function (x) {
          var link = el('a', 'yo-row', null, { href: '/?you=' + x[3] });
          link.append(el('span', 'yo-row__ico', MM.dom.icon(x[0])),
            el('span', 'yo-row__label', [x[1], el('small', null, x[2])]),
            el('span', 'yo-row__value', x[4]), MM.dom.icon('i-chevron-right'));
          extras.appendChild(link);
        });
        extras.hidden = !want.length;
        headline();
      });
    }

    /* *away*: the person has been somewhere else, as in NZBGet's own settings. */
    function read(away) {
      /* Back from mending it elsewhere: a row may leave the things left to do. */
      if (away) Object.keys(stood).forEach(function (name) { if (faulted(stood[name])) delete stood[name]; });
      paintExtras();
      (away ? ctx.back() : ctx.reload()).catch(function () {
        if (!ctx.state) say('Couldn’t check just now.', true);
      });
    }

    ctx.hide = function (name) {
      shut();
      var list = (ctx.state.hidden || []).filter(function (n) { return n !== name; }).concat(name);
      MM.save.put({ overview_hidden: list }, { said: 'Taken off the list' });
    };
    ctx.show = function (name) {
      if (!rows[name]) return;
      show(name);
      rows[name].hd.focus({ preventScroll: true });
    };
    ctx.done = function (name, note) {
      if (open === name) {
        shut();
        var at = D.activeElement;
        if (!at || at.contains(box)) rows[name].hd.focus({ preventScroll: true });
      }
      if (note) MM.parts.say(note);
      /* What the person has just done may move any row. */
      stood = {};
      read();
    };
    ctx.on(draw);
    say('Looking…');

    D.addEventListener('mm:saved', function (e) {
      if (shown && e.detail.keys.some(function (k) { return k === 'overview_hidden' || k === 'base_url'; })) read();
    });
    D.addEventListener('visibilitychange', function () { if (!D.hidden && shown) read(true); });

    return {
      arrive: function (path) {
        wanted = path.split('/')[2] || null;
        if (ORDER.indexOf(wanted) < 0) wanted = null;
        /* Come to again, everything stands where it now belongs. */
        if (gone) stood = {};
        gone = false;
        shown = true;
        read();
      },
      leave: function () {
        shown = false;
        gone = true;
        wanted = null;
      },
    };
  }

  var page = D.getElementById('su-page');
  var mounted = mount(D.getElementById('su'));
  D.addEventListener('mm:you-shown', function (e) {
    if (!e.detail || e.detail.group !== 'setup') return;
    var view = MM.dom.q('#you .you-view[data-view="' + (e.detail.path === 'settings/setup' ? e.detail.path : 'settings/setup/*') + '"]');
    if (view && page.parentNode !== view) view.appendChild(page);
    mounted.arrive(e.detail.path);
  });
  D.addEventListener('mm:you-hidden', function (e) {
    if (e.detail && e.detail.group === 'setup') mounted.leave();
  });
})();
