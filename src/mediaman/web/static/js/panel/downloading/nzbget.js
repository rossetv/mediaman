/**
 * panel/downloading/nzbget.js — NZBGet's page: connecting it, or how it stands, its switch and
 * connection, and behind More its order, the folders it calls by another name and removing it.
 *
 * Load after indexer.js, whose D.fromProblem makes a problem's lead.
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var W = MM.settings.downloadingWords;
  var C = MM.settings.downloadingConnect;
  var CLIENTS = '/api/engine/clients';
  var MAPPINGS = '/api/engine/path-mappings';
  var PRIORITIES = [[100, 'First of all'], [50, 'Sooner'], [0, 'In turn'], [-50, 'Later'], [-100, 'Last of all']];
  // The input of this view that each name of connect.js's stands for.
  var INPUTS = { url: 'url', username: 'user', password: 'key' };

  var el = MM.dom.el;

  /* What leads the page. With no category for a library NZBGet is not "Working" either. */
  function ofNzbget(data) {
    return (data.problems || []).filter(function (p) {
      return p.about === 'nzbget' && p.level !== 'wait' || p.code === 'category_missing' || p.code === 'nzbget_renames';
    })[0];
  }

  function answer(v) {
    var client = D.data.nzbget;
    var test = { what: 'nzbget' };
    if (!client.enabled) return { key: 'off', title: 'Switched off', text: ['Nothing is sent to it.'] };
    var p = ofNzbget(D.data);
    if (p) {
      var a = D.fromProblem(v, p);
      // Test stands beside the title, so a check of NZBGet is not offered twice.
      a.acts = a.acts.filter(function (act) { return act[0] !== 'go:settings/downloading/nzbget' && act[0] !== 'check:nzbget'; });
      a.test = test;
      return a;
    }
    var days = client.history_days;
    var kept = days ? 'Keeps its history for ' + D.plural(days, 'day') + '.' : '';
    var proven = D.data.proven_at ? 'A real download last went through on ' + W.dayOf(D.data.proven_at) + '.' : '';
    return {
      key: 'ok', title: D.data.checking ? 'Checking…' : 'Working',
      text: [kept, proven, client.set].filter(Boolean).length ? [kept, proven, client.set] : ['mediaman can reach it.'], test: test
    };
  }

  function options() { return PRIORITIES.map(function (o) { return { value: o[0], label: o[1] }; }); }

  function priority(client, key, label) {
    var list = options();
    // A number from elsewhere stays as it is until someone picks another.
    if (!list.some(function (o) { return o.value === client[key]; })) list.push({ value: client[key], label: String(client[key]) });
    var control = D.mark(MM.controls.choice({
      label: label, value: client[key], options: list,
      onChange: function (value) {
        D.set(CLIENTS + '/' + client.id, key, Number(value), client[key], control, function (data) {
          return (data.nzbget || {})[key];
        });
      }
    }), key);
    return control.el;
  }

  /* An address, user name or password is kept only once NZBGet answers with it. */
  function connection(control, typed) {
    var input = control.el.querySelector('input');
    var done = MM.parts.wait(control.el.querySelector('button'), 'Checking…');
    C.nzbget(typed, D.data).then(function (result) {
      done();
      if (result.id === null) { D.refuse(input, result.text); return; }
      input.removeAttribute('data-typed');
      if (!result.checked) MM.parts.say(result.text, { error: true });
      else MM.parts.say('Saved.');
      D.paint(result.data);
    }, function (err) {
      done();
      D.failed(err);
    });
  }

  function connected(f, label, value, typedOf, wrong) {
    var control = D.field(f, label, value, function (text) {
      text = text.trim();
      var why = wrong ? wrong(text) : '';
      if (why) { D.refuse(control.el.querySelector('input'), why); return; }
      connection(control, typedOf(text));
    });
    return control.el;
  }

  function askPassword() {
    var client = D.data.nzbget;
    var lost = false;
    MM.panel.services.save({
      name: 'NZBGet',
      send: function (value) {
        return MM.api.put(CLIENTS + '/' + client.id, { password: value }).then(D.reload, function (err) {
          if (err && err.data && err.data.message) {
            err.data.message = err.data.message.replace(/, so nothing was (saved|changed)\.$/, '.');
          }
          if (!err || !err.status || err.status >= 500) {
            lost = true;
            MM.parts.say('mediaman didn’t answer, so it may have the new password. Test it to be sure.', { error: true });
            return D.reload();
          }
          throw err;
        });
      }
    }, 'password', {
      title: 'New password',
      text: 'NZBGet’s main login. Its add-only one can’t do enough.',
      label: 'Password'
    }).then(function (result) {
      if (result.saved && !lost) MM.parts.say('Saved.');
    });
  }

  /* ── Folders with two names ── */

  /* One pair is edited here; more have their page under Libraries. */
  function folders(v, client) {
    var box = v.root.querySelector('[data-folders]');
    MM.api.get(MAPPINGS).then(function (got) {
      if (!box.isConnected) return;
      var mine = got.mappings.filter(function (m) { return m.client_id === client.id; });
      v.mapping = mine[0] || null;
      if (mine.length > 1) {
        box.replaceChildren(D.box([el('button', 'yo-row', [
          el('span', 'yo-row__label', 'Folders with two names'),
          el('span', 'yo-row__value', D.plural(mine.length, 'folder')),
          MM.dom.icon('i-chevron-right')
        ], { type: 'button', 'data-you-go': 'settings/libraries/paths' })]));
        return;
      }
      pair(box, client, v.mapping);
    }, function () {
      if (box.isConnected) box.replaceChildren(el('p', 'gl-note', 'The folders didn’t load.'));
    });
  }

  function pair(box, client, mapping) {
    function input(f, label, value) {
      var node = el('input', 'inp dl-wide', null, {
        type: 'text', placeholder: 'None', autocomplete: 'off', spellcheck: 'false', 'aria-label': label, 'data-f': f, 'data-changes': ''
      });
      node.value = value;
      return node;
    }
    var from = input('from', 'Folder in NZBGet', mapping ? mapping.remote_prefix : '');
    var to = input('to', 'Folder in mediaman', mapping ? mapping.local_prefix : '');
    var save = el('button', 'gl-btn gl-btn--main', 'Save', {
      type: 'button', 'aria-label': 'Save the folders', 'data-changes': '', 'data-f': 'save-folders'
    });
    save.hidden = true;
    function draw() {
      save.hidden = from.value === (mapping ? mapping.remote_prefix : '') && to.value === (mapping ? mapping.local_prefix : '');
    }
    function send() {
      if (save.hidden || save.getAttribute('aria-disabled') === 'true') return;
      var remote = from.value.trim();
      var local = to.value.trim();
      if (remote && !local) { D.refuse(to, 'Give the folder’s path in mediaman.'); return; }
      if (local && !remote) { D.refuse(from, 'Give the folder’s path in NZBGet.'); return; }
      if (local && local.charAt(0) !== '/') { D.refuse(to, 'Type the whole path, starting with a slash.'); return; }
      var done = MM.parts.wait(save, 'Saving…');
      MM.reauth.run(function () {
        var add = remote ? MM.api.post(MAPPINGS, { client_id: client.id, remote_prefix: remote, local_prefix: local }) : Promise.resolve();
        return add.then(function (got) {
          // The same name in NZBGet replaces the pair by itself.
          var old = mapping && (!remote || mapping.remote_prefix.replace(/\/+$/, '') !== remote.replace(/\/+$/, ''));
          return (old ? MM.api.delete(MAPPINGS + '/' + mapping.id) : Promise.resolve()).then(function () { return got; });
        });
      }, { what: 'save the folders' }).then(function (got) {
        done();
        from.removeAttribute('data-typed');
        to.removeAttribute('data-typed');
        MM.parts.say((got && got.note) || 'Saved.');
        folders(D.current(), client);
        D.reload();
      }, function (err) {
        done();
        if (err && err.error === 'not_a_folder') D.refuse(to, 'mediaman can’t find that folder. Check the path, and that mediaman can open it.');
        else D.failed(err);
      });
    }
    [from, to].forEach(function (node) {
      node.addEventListener('input', draw);
      node.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); send(); } });
    });
    save.addEventListener('click', send);
    box.replaceChildren(D.heading('Folders with two names'), D.box([
      D.row('In NZBGet', 'Only when the two see one folder under different paths.', from),
      D.row('In mediaman', null, el('span', 'gl-typed', [to, save]))
    ]));
  }

  /* ── The view ── */

  function shownOf(client) {
    return JSON.stringify([client.url, client.username, client.has_password, client.enabled, client.priority_user, client.priority_auto]);
  }

  function cards(v) {
    var client = D.data.nzbget;
    var box = v.root.querySelector('[data-cards]');
    var fold = box.querySelector('.gl-fold');
    var open = !!fold && fold.classList.contains('is-open');
    var had = box.contains(document.activeElement) && document.activeElement.getAttribute('data-f');
    var url = CLIENTS + '/' + client.id;
    var password = el('button', 'gl-btn', client.has_password ? 'Replace' : 'Add', {
      type: 'button', 'data-changes': '', 'data-act': 'password', 'data-f': 'key',
      'aria-label': (client.has_password ? 'Replace the saved' : 'Add the') + ' password'
    });
    var hidden = el('div', null, null, { 'data-folders': '' });
    var remove = el('div', 'dl-last', el('button', 'gl-btn gl-btn--delete', 'Remove NZBGet',
      { type: 'button', 'data-changes': '', 'data-act': 'remove' }));
    box.replaceChildren.apply(box, [
      D.box([D.row('Send downloads to NZBGet', null, D.toggle(url, 'enabled', 'Send downloads to NZBGet', client.enabled,
        function (data) { return (data.nzbget || {}).enabled; }))]),
      D.heading('Connection'),
      D.box([
        D.row('Address', null, connected('url', 'Address', client.url, function (value) {
          return { url: value };
        }, function (value) { return C.badUrl(/^[a-z]+:\/\//i.test(value) || !value ? value : 'http://' + value); })),
        D.row('User name', null, connected('user', 'User name', client.username || '', function (value) { return { username: value }; })),
        D.row('Password', client.has_password ? 'Saved' : 'Not set', password)
      ])
    ].concat(D.more([
      D.heading('Order in NZBGet'),
      D.box([
        D.row('What someone asked for', null, priority(client, 'priority_user', 'What someone asked for')),
        D.row('Everything else', 'Upgrades, and what mediaman picks up by itself.', priority(client, 'priority_auto', 'Everything else'))
      ]),
      hidden,
      remove
    ], open)));
    v.shownOf = shownOf(client);
    folders(v, client);
    if (had) {
      var back = box.querySelector('[data-f="' + had + '"]');
      if (back) back.focus({ preventScroll: true });
    }
  }

  function remove() {
    var client = D.data.nzbget;
    var n = client.under_way;
    MM.parts.confirm({
      title: 'Remove NZBGet?',
      text: 'Nothing downloads until another is connected. ' +
        (n ? D.plural(n, 'download') + ' there ' + (n === 1 ? 'is' : 'are') + ' no longer followed. ' : '') +
        'Its password and folder names go for good.',
      ok: 'Remove', danger: true
    }).then(function (yes) {
      if (!yes) return;
      MM.reauth.run(function () {
        return MM.api.delete(CLIENTS + '/' + client.id).catch(function (err) {
          if (err && err.status === 404) return null;
          throw err;
        });
      }, { what: 'remove it' }).then(function () {
        MM.you.up();
        // What has gone is not there to put back.
        MM.parts.say('Removed NZBGet.');
        return D.reload();
      }, D.failed);
    });
  }

  /* ── Connecting ── */

  function connectHtml() {
    function label(f, text, attrs) {
      return '<label>' + text + '<input class="gl-field" data-f="' + f + '" autocapitalize="off" spellcheck="false" data-changes ' +
        attrs + '></label>';
    }
    return '<form data-connect novalidate><div class="gl-lead"><p>The program that does the downloading.</p></div>' +
      '<div class="gl-group"><div class="dl-fields">' +
      label('url', 'Address', 'type="text" inputmode="url" autocomplete="off" placeholder="http://nzbget.example.com:6789"') +
      label('user', 'User name', 'type="text" autocomplete="off" placeholder="nzbget"') +
      label('key', 'Password', 'type="password" autocomplete="new-password"') +
      '</div></div><p class="dl-help">NZBGet’s main login. Its add-only one can’t do enough.</p>' +
      '<div class="dl-foot"><button type="submit" class="gl-btn gl-btn--main" data-changes>Connect and check</button></div></form>';
  }

  function connect(v, form) {
    if (form.dlSending) return;
    var input = function (f) { return form.querySelector('[data-f="' + f + '"]'); };
    var typed = {};
    ['url', 'user', 'key'].forEach(function (f) { typed[f] = input(f).value.trim(); });
    if (typed.url && !/^[a-z]+:\/\//i.test(typed.url)) typed.url = 'http://' + typed.url;
    var why = C.badUrl(typed.url);
    if (why) { D.refuse(input('url'), why); return; }
    form.dlSending = true;
    var fields = Array.prototype.slice.call(form.querySelectorAll('input'));
    fields.forEach(function (field) { field.readOnly = true; });
    var done = MM.parts.wait(form.querySelector('[type="submit"]'), 'Checking…');
    function over() {
      form.dlSending = false;
      fields.forEach(function (field) { field.readOnly = false; });
      done();
    }
    C.nzbget({ url: typed.url, username: typed.user, password: typed.key }, D.data).then(function (result) {
      over();
      if (result.id === null) {
        D.refuse(input(INPUTS[result.field] || 'url'), result.text);
        return;
      }
      if (!result.checked || result.text) MM.parts.say(result.text, { error: true });
      else MM.parts.say('NZBGet is connected.');
      var stayed = D.current() === v;
      D.paint(result.data);
      if (stayed && !result.field && !result.text) MM.you.up();
    }, function (err) {
      over();
      D.failed(err);
    });
  }

  /* The whole view, for the NZBGet there is, or to connect one. */
  function build(v) {
    var client = D.data.nzbget;
    v.id = client ? client.id : null;
    if (!client) {
      v.root.innerHTML = connectHtml();
      var form = v.root.querySelector('[data-connect]');
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        connect(v, form);
      });
      return;
    }
    v.root.innerHTML = '<div data-own></div><div data-cards></div>';
    D.lead(v.root.querySelector('[data-own]'), answer(v));
    cards(v);
  }

  D.register('nzbget', {
    title: function () { return 'NZBGet'; },
    draw: build,
    redraw: function (v) {
      var client = D.data.nzbget;
      if ((client ? client.id : null) !== v.id) { build(v); return; }
      if (!client) return;
      D.lead(v.root.querySelector('[data-own]'), answer(v));
      if (v.shownOf !== shownOf(client) && !D.typed(v.root.querySelector('[data-cards]'))) cards(v);
    },
    press: function (v, button) {
      var act = button.getAttribute('data-act');
      if (act === 'password') askPassword();
      else if (act === 'remove') remove();
    }
  });
})();
