/**
 * settings/files/paths.js — Finished downloads: asked about only while mediaman cannot find the
 * folder NZBGet finishes them in. The view is the one field that says where that folder is, with
 * what was saved before to be read.
 *
 *   F.finished.read()     asks what Downloading asks; resolves once it has, well or not
 *   F.finished.wrong()    whether there is a folder mediaman cannot find
 *
 * Saving needs the password. What a new entry takes the place of is removed once it is in.
 */
(function () {
  'use strict';

  var F = MM.settings.files;
  var API = '/api/engine/path-mappings';
  var ASK = 'Changing where downloads are found needs your password.';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var NO_FOLDER = 'mediaman can’t find that folder. Check the path, and that mediaman can open it.';
  var WORDS = { title: 'Confirm it’s you', descText: ASK, confirmLabel: 'Confirm' };

  var view = null;
  var client = null; // NZBGet, as Downloading's read names it
  var unseen = []; // the folders, by NZBGet's name for them, that it says mediaman cannot find

  function read() {
    return MM.api.get('/api/engine/downloading').then(function (got) {
      client = got.nzbget;
      unseen = [];
      (got.problems || []).forEach(function (p) {
        if (p.code !== 'folder_unseen') return;
        (p.path ? [p.path] : (p.folders || []).map(function (f) { return f[1]; })).forEach(function (path) {
          if (unseen.indexOf(path) === -1) unseen.push(path);
        });
      });
    }, function () { /* what was known stays */ });
  }

  /* What is to be mended: {client_id, remote, local}; a saved entry whose folder is gone too. */
  function broken() {
    var out = [];
    function add(clientId, remote, local) {
      if (out.every(function (o) { return o.remote !== remote; })) out.push({ client_id: clientId, remote: remote, local: local });
    }
    var mappings = F.data ? F.data.mappings : [];
    if (client) {
      unseen.forEach(function (remote) {
        var had = mappings.filter(function (m) { return m.client_id === client.id && m.remote_prefix === remote; })[0];
        add(client.id, remote, had ? had.local_prefix : '');
      });
    }
    mappings.forEach(function (m) { if (m.exists === false) add(m.client_id, m.remote_prefix, m.local_prefix); });
    return out;
  }

  function savedHtml(m) {
    var theirs = '<b>' + F.esc(m.remote_prefix) + '</b>';
    var ours = '<b>' + F.esc(m.local_prefix) + '</b>';
    if (m.exists === false) {
      return '<p class="stxf-foot stxf-warn">mediaman can’t find ' + ours + ', saved for NZBGet’s ' + theirs + '.</p>';
    }
    return '<p class="stxf-foot">NZBGet’s ' + theirs + ' is ' + ours + ' here.' +
      (m.exists === null ? ' Its disk didn’t answer. <button type="button" class="setg-retry" data-again>Check again</button>' : '') + '</p>';
  }

  function formHtml(o, i) {
    return '<div class="setg-card"><div class="setg-card-bd setg-card-bd--pad"><form class="stxl-mapf" data-mend="' + i + '" novalidate>' +
      '<label class="fld"><span class="fld-lbl">What mediaman calls ' + F.esc(o.remote) + '</span><input class="inp inp--mono" type="text"' +
      ' value="' + F.esc(o.local) + '" placeholder="/data/downloads/done" autocapitalize="off" autocomplete="off" spellcheck="false"></label>' +
      '<p class="stxl-err" role="alert" hidden></p><div class="stxl-mapf__a"><button type="submit" class="btn btn--secondary">Save</button></div></form></div></div>';
  }

  function paint() {
    if (!view || !view.body.isConnected) return;
    var mend = broken();
    var out = F.head(view) + (mend.length ? mend.map(formHtml).join('') : '<p class="stxf-foot">mediaman can find finished downloads.</p>') +
      F.data.mappings.map(savedHtml).join('');
    // Drawn again only when it says something else, so that what is being typed stays.
    if (out === view.html) return;
    view.html = out;
    view.mend = mend;
    view.body.innerHTML = out;
    Array.prototype.forEach.call(view.body.querySelectorAll('form'), wireForm);
  }

  function wireForm(form) {
    var o = view.mend[Number(form.getAttribute('data-mend'))];
    var input = form.querySelector('input');
    var err = form.querySelector('.stxl-err');
    var button = form.querySelector('.btn');
    var saving = false;

    function refuse(message) {
      err.textContent = message;
      err.hidden = false;
      input.setAttribute('aria-invalid', 'true');
      input.focus();
    }

    function busy(on) {
      saving = on;
      button.disabled = on;
      button.innerHTML = (on ? '<span class="btn-spinner"></span>' : '') + 'Save';
    }

    form.addEventListener('input', function () {
      input.removeAttribute('aria-invalid');
      err.hidden = true;
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (saving) return;
      var here = input.value.trim();
      if (here.charAt(0) !== '/') { refuse('Type the whole path, starting with a slash.'); return; }
      err.hidden = true;
      busy(true);
      // The older of two entries for one folder is the one used, so it has to go.
      var old = F.data.mappings.filter(function (m) { return m.client_id === o.client_id && m.remote_prefix === o.remote; });
      var note = null;
      var body = { client_id: o.client_id, remote_prefix: o.remote, local_prefix: here };
      MM.reauth.run(function () { return MM.api.post(API, body); }, WORDS).then(function (got) {
        note = got.note;
        return old.reduce(function (before, m) {
          return before.then(function () {
            return MM.reauth.run(function () { return MM.api['delete'](API + '/' + m.id); }, WORDS);
          });
        }, Promise.resolve());
      }).then(function () {
        return Promise.all([F.reload(), read()]);
      }).then(function () {
        busy(false);
        paint();
        F.home.paint();
        // A note says what is still wrong: it is never good news.
        if (note) window.UIFeedback.error(note);
        else window.UIFeedback.success('Saved');
      }, function (failure) {
        busy(false);
        if (failure.error === 'reauth_cancelled') return;
        if (failure.error === 'not_a_folder') refuse(NO_FOLDER);
        else refuse(failure.status && failure.status < 500 ? MM.api.messageOf(failure, NO_ANSWER) : NO_ANSWER);
      });
    });
  }

  F.register('paths', {
    title: function () { return 'Finished downloads'; },
    draw: function (v) {
      view = v;
      v.html = null;
      v.body.addEventListener('click', function (e) {
        var again = e.target.closest('[data-again]');
        if (!again || again.getAttribute('aria-disabled') === 'true') return;
        again.setAttribute('aria-disabled', 'true');
        again.textContent = 'Checking…';
        F.reload().then(function () { v.html = null; paint(); });
      });
      paint();
      read().then(paint);
    },
    redraw: paint,
    gone: function () { view = null; }
  });

  F.finished = { read: read, wrong: function () { return broken().length > 0; } };
})();
