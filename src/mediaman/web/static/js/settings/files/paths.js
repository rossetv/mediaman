/**
 * settings/files/paths.js — Finished downloads: the same folder as the download client names it
 * and as mediaman sees it.
 *
 * Adding and removing need the password. A removal is sent late (F.later), so the password is
 * asked for before the row goes, not once the request is refused.
 */
(function () {
  'use strict';

  var F = MM.settings.files;
  var API = '/api/engine/path-mappings';
  var ASK = 'Changing where downloads are found needs your password.';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var NO_FOLDER = 'mediaman can’t find that folder. Check the path, and that mediaman can open it.';
  var SPARE_MS = 30000; // of the password's time, kept for the toast that waits on Undo

  var view = null;
  var removing = new Set(); // taken off the page, and not yet gone from the server

  function wordsOf(err) {
    return err && err.status && err.status < 500 ? MM.api.messageOf(err, NO_ANSWER) : NO_ANSWER;
  }

  /* Resolves true once the server will take the change, false where the person backed out. It is
     asked each time: it may stop taking a password before the time it gave for it is up. */
  function confirmed() {
    return MM.api.get('/api/account/plex').then(function (account) {
      return account.password_good_for * 1000 > SPARE_MS || askPassword();
    }, function (err) {
      window.UIFeedback.error(wordsOf(err));
      return false;
    });
  }

  function askPassword() {
    return new Promise(function (resolve) {
      MM.reauth.openModal({
        title: 'Confirm it’s you',
        descText: ASK,
        confirmLabel: 'Confirm',
        onSubmit: function (password) {
          return MM.reauth.submit(password).then(function () {
            resolve(true);
            return { ok: true };
          }, function (err) {
            return { ok: false, error: MM.api.messageOf(err, 'Couldn’t check the password. Try again.') };
          });
        },
        onCancel: function () { resolve(false); }
      });
    });
  }

  function rowHtml(m, fresh) {
    var found = m.exists === true ? '<span class="conn-dot ok" role="img" aria-label="Found"></span>' : '';
    var again = '<button type="button" class="setg-retry" data-again>Check again</button>';
    var wrong = m.exists === false ? '<p class="stxl-bad">Can’t be found, so finished downloads wait. ' + again + '</p>'
      : m.exists === null ? '<p class="stxl-unread">The disk didn’t answer. ' + again + '</p>' : '';
    return '<div class="setg-row stxl-map' + (m.id === fresh ? ' is-swapping-in' : '') + '"><div><dl>' +
      '<dt>In ' + F.esc(m.client || 'the download client') + '</dt><dd>' + F.esc(m.remote_prefix) + '</dd>' +
      '<dt>In mediaman</dt><dd>' + F.esc(m.local_prefix) + found + '</dd></dl>' + wrong + '</div><div>' +
      '<button type="button" class="btn btn--icon stxl-del" aria-label="Remove ' + F.esc(m.local_prefix) +
      '" data-x="' + m.id + '">' + F.ico('i-trash-can') + '</button></div></div>';
  }

  function list(fresh) {
    if (!view) return;
    var maps = F.data.mappings.filter(function (m) { return !removing.has(m.id); });
    view.body.querySelector('[data-maps]').innerHTML = maps.length ? '<div class="setg-card"><div class="setg-card-bd">' +
      maps.map(function (m) { return rowHtml(m, fresh); }).join('') + '</div></div>' : '';
    var heading = view.body.querySelector('[data-addh]');
    if (heading) heading.hidden = !maps.length;
  }

  /* The home view reads F.data, so it is changed with the row. */
  function drop(id) {
    F.data.mappings = F.data.mappings.filter(function (m) { return m.id !== id; });
  }

  function restore(mapping) {
    removing.delete(mapping.id);
    drop(mapping.id);
    F.data.mappings = F.data.mappings.concat([mapping]).sort(function (a, b) { return a.id - b.id; });
    list(mapping.id);
  }

  function remove(id, row) {
    confirmed().then(function (yes) {
      var mapping = F.data.mappings.filter(function (m) { return m.id === id; })[0];
      if (!yes || !mapping || removing.has(id)) return;
      removing.add(id);
      drop(id);
      F.leave(row).then(function () { list(); });
      F.later('Removed', { method: 'DELETE', url: API + '/' + id }, function () { restore(mapping); }).then(function (got) {
        if (!got) return;
        drop(id);
        removing.delete(id);
      }, function (err) {
        // Removed by someone else meanwhile: it is gone, as asked.
        if (err && err.status === 404) { removing.delete(id); return; }
        restore(mapping);
        window.UIFeedback.error(wordsOf(err));
      });
    });
  }

  function checkAgain(id) {
    var before = F.data;
    F.reload().then(function () {
      var mapping = F.data.mappings.filter(function (m) { return m.id === id; })[0];
      if (mapping) F.checked(F.data !== before, mapping.local_prefix, mapping.exists);
      list();
    });
  }

  function formHtml(client) {
    function field(label, name, placeholder) {
      return '<label class="fld"><span class="fld-lbl">' + label + '</span><input class="inp inp--mono" name="' + name +
        '" type="text" placeholder="' + placeholder + '" autocapitalize="off" autocomplete="off" spellcheck="false"></label>';
    }
    return '<h3 class="yo-group__head" data-addh>Add a folder</h3><div class="setg-card"><div class="setg-card-bd setg-card-bd--pad">' +
      '<form class="stxl-mapf" novalidate><div class="fld-row">' + field('In ' + F.esc(client.name), 'there', '/downloads/done') +
      field('In mediaman', 'here', '/data/downloads/done') + '</div><p class="stxl-err" role="alert" hidden></p>' +
      '<div class="stxl-mapf__a"><button type="submit" class="btn btn--secondary">Add</button></div></form></div></div>';
  }

  function noClient() {
    return '<div class="setg-card"><div class="tv-empty"><b>No download client is on</b>Finished downloads are found through one.' +
      '<div class="stxl-act"><button type="button" class="btn btn--secondary btn--sm" data-you-go="settings/downloading">Downloading</button></div></div></div>';
  }

  function wireForm(form) {
    var client = F.data.client;
    var inputs = Array.prototype.slice.call(form.querySelectorAll('input'));
    var err = form.querySelector('.stxl-err');
    var button = form.querySelector('.btn');
    var adding = false;

    function refuse(input, message) {
      err.textContent = message;
      err.hidden = false;
      input.setAttribute('aria-invalid', 'true');
      input.focus();
    }

    function busy(on) {
      adding = on;
      button.disabled = on;
      button.innerHTML = (on ? '<span class="btn-spinner"></span>' : '') + 'Add';
    }

    form.addEventListener('input', function (e) {
      e.target.removeAttribute('aria-invalid');
      err.hidden = true;
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (adding) return;
      var there = inputs[0].value.trim();
      var here = inputs[1].value.trim();
      if (!/^(\/|\\\\|[A-Za-z]:[\\/])/.test(there)) { refuse(inputs[0], 'Type the whole path, as ' + client.name + ' shows it.'); return; }
      if (here.charAt(0) !== '/') { refuse(inputs[1], 'Type the whole path, starting with a slash.'); return; }
      err.hidden = true;
      busy(true);
      var body = { client_id: client.id, remote_prefix: there, local_prefix: here };
      MM.reauth.run(function () { return MM.api.post(API, body); }, { title: 'Confirm it’s you', descText: ASK, confirmLabel: 'Confirm' }).then(function (got) {
        busy(false);
        inputs.forEach(function (input) { input.value = ''; });
        // The server looked for the folder before it took it; a note says it is still not there.
        F.data.mappings = F.data.mappings.concat([Object.assign({ client: client.name, exists: !got.note }, got.mapping)]);
        list(got.mapping.id);
        window.UIFeedback.success(got.note || 'Found, and added');
      }, function (failure) {
        busy(false);
        if (failure.error === 'reauth_cancelled') return;
        if (failure.error === 'not_a_folder') refuse(inputs[1], NO_FOLDER);
        else refuse(inputs[1], wordsOf(failure));
      });
    });
  }

  F.register('paths', {
    title: function () { return 'Finished downloads'; },
    draw: function (v) {
      view = v;
      var client = F.data.client;
      v.body.innerHTML = '<div class="setg-block">' +
        F.head(v, client ? 'Only needed when ' + F.esc(client.name) + ' and mediaman see the same folder at different paths.' : '') +
        '<div data-maps></div>' + (client ? formHtml(client) : noClient()) + '</div>';
      v.body.addEventListener('click', function (e) {
        var x = e.target.closest('[data-x]');
        var again = e.target.closest('[data-again]');
        if (x) remove(Number(x.getAttribute('data-x')), x.closest('.stxl-map'));
        else if (again && again.getAttribute('aria-disabled') !== 'true') {
          again.setAttribute('aria-disabled', 'true');
          again.textContent = 'Checking…';
          checkAgain(Number(again.closest('.stxl-map').querySelector('[data-x]').getAttribute('data-x')));
        }
      });
      list();
      var form = v.body.querySelector('form');
      if (form) wireForm(form);
    },
    redraw: function () { list(); },
    gone: function () { view = null; }
  });
})();
