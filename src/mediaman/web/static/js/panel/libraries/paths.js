/**
 * panel/libraries/paths.js — Finished downloads: the folders NZBGet and mediaman know under two
 * names, each pair changed or removed where it stands, and one more added. A folder NZBGet
 * finishes downloads in that mediaman cannot find is asked for as a pair of its own.
 *
 *   F.finished.read()     asks what Downloading asks; resolves once it has, well or not
 *   F.finished.wrong()    whether there is a folder mediaman cannot find
 *
 * A pair waits for its Save. Saving and removing ask who you are; removing offers Undo.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var API = '/api/engine/path-mappings';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var NO_FOLDER = 'mediaman can’t find that folder. Check the path, and that mediaman can open it.';
  var WORDS = { what: 'change where downloads are found' };

  var view = null;
  var client = null; // NZBGet, as Downloading's read names it
  var unseen = []; // the folders, by NZBGet's name for them, that it says mediaman cannot find
  var drawn = {}; // by pair: {signature, node, typed()}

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

  /* The saved pairs, then the folders that need one. */
  function pairs() {
    var out = (F.data ? F.data.mappings : []).map(function (m) {
      return {
        key: 'm' + m.id, id: m.id, client: m.client_id, remote: m.remote_prefix, local: m.local_prefix,
        gone: m.exists === false, silent: m.exists === null,
        unseen: !!client && m.client_id === client.id && unseen.indexOf(m.remote_prefix) !== -1
      };
    });
    if (client) {
      unseen.forEach(function (remote) {
        if (out.some(function (p) { return p.client === client.id && p.remote === remote; })) return;
        out.push({ key: 'u' + remote, id: null, client: client.id, remote: remote, local: '', unseen: true });
      });
    }
    return out;
  }

  function redraw() {
    return Promise.all([F.load(), read()]).then(paint);
  }

  function asked(request) { return MM.reauth.run(request, WORDS); }

  function why(err) { return err.status && err.status < 500 ? MM.api.messageOf(err, NO_ANSWER) : NO_ANSWER; }

  function add(pair) {
    return MM.api.post(API, { client_id: pair.client, remote_prefix: pair.remote, local_prefix: pair.local });
  }

  function bare(path) { return path.replace(/\/+$/, ''); }

  /* Adding takes the place of any pair for the same name, so one saved since would be lost. */
  function putBack(pair) {
    MM.api.get(API).then(function (got) {
      var taken = got.mappings.some(function (m) { return m.client_id === pair.client && bare(m.remote_prefix) === bare(pair.remote); });
      if (!taken) return asked(function () { return add(pair); }).then(redraw);
      MM.parts.say('Nothing to undo: it has been changed since.');
      return redraw();
    }).catch(function (err) {
      if (err.error !== 'reauth_cancelled') MM.parts.say(why(err), { error: true });
    });
  }

  function remove(pair) {
    asked(function () { return MM.api['delete'](API + '/' + pair.id); }).then(function () {
      MM.parts.say('Folders removed', { undo: function () { putBack(pair); } });
      return redraw();
    }, function (err) {
      if (err.error !== 'reauth_cancelled') MM.parts.say(why(err), { error: true });
    });
  }

  /* One pair; *pair* with no id is not saved yet. */
  function block(pair) {
    var about = pair.remote || 'the new pair';
    function input(label, value) {
      var node = el('input', 'inp lb-words', null, {
        type: 'text', placeholder: 'None', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false',
        'aria-label': label + ', for ' + about, 'data-changes': ''
      });
      node.value = value;
      return node;
    }
    function row(label, control) {
      return el('div', 'setg-row', [el('div', null, el('div', 'setg-row-lbl', label)), el('div', null, control)]);
    }
    var from = input('In NZBGet', pair.remote);
    var to = input('In mediaman', pair.local);
    var save = el('button', 'gl-btn gl-btn--main', 'Save', { type: 'button', 'aria-label': 'Save the folders, for ' + about, 'data-changes': '' });
    var error = el('p', 'gl-note gl-amber', null, { role: 'alert' });
    var saving = false;
    error.hidden = true;

    function typed() { return from.value !== pair.remote || to.value !== pair.local; }
    function draw() { save.hidden = !typed(); }

    function refuse(field, message) {
      error.textContent = message;
      error.hidden = false;
      field.setAttribute('aria-invalid', 'true');
      field.focus();
    }

    function send() {
      if (saving || !typed() || save.getAttribute('aria-disabled') === 'true') return;
      var next = { client: pair.client, remote: from.value.trim(), local: to.value.trim() };
      if (!next.remote) return refuse(from, 'Give the folder’s path in NZBGet.');
      if (next.local.charAt(0) !== '/') return refuse(to, 'Type the whole path, starting with a slash.');
      saving = true;
      var done = MM.parts.wait(save, 'Saving…');
      // The server puts it in the place of an earlier pair for the same name; another name is another pair.
      var moved = pair.id && bare(next.remote) !== bare(pair.remote);
      var note = null;
      asked(function () { return add(next); }).then(function (got) {
        note = got.note;
        return moved ? asked(function () { return MM.api['delete'](API + '/' + pair.id); }) : null;
      }).then(function () {
        saving = false;
        done();
        // Stored: the next drawing takes it from what was read.
        delete drawn[pair.key];
        if (view && pair.key === 'new') view.adding = false;
        // A note says what is still wrong: it is never good news.
        MM.parts.say(note || 'Saved', { error: !!note });
        return redraw();
      }, function (err) {
        saving = false;
        done();
        if (err.error === 'reauth_cancelled') return;
        refuse(to, err.error === 'not_a_folder' ? NO_FOLDER : why(err));
      });
    }

    [from, to].forEach(function (node) {
      node.addEventListener('input', function () {
        node.removeAttribute('aria-invalid');
        error.hidden = true;
        draw();
      });
      node.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); send(); } });
    });
    save.addEventListener('click', send);
    draw();

    var rows = [row('In NZBGet', from), row('In mediaman', el('span', 'gl-typed', [to, save]))];
    var said = pair.gone ? 'mediaman can’t find ' + pair.local + '.'
      : pair.unseen ? 'mediaman can’t find NZBGet’s finished folder.'
      : pair.silent ? 'Its disk didn’t answer.' : '';
    var parts = [el('div', 'gl-group', rows), said ? el('p', 'gl-note gl-amber', said) : null, error];
    if (pair.silent) {
      var again = el('button', 'gl-link', 'Check again', { type: 'button' });
      again.addEventListener('click', function () { redraw(); });
      parts.push(again);
    }
    if (pair.id) {
      var bin = el('button', 'gl-link', 'Remove', { type: 'button', 'aria-label': 'Remove the folders, for ' + about, 'data-changes': '' });
      bin.addEventListener('click', function () { remove(pair); });
      parts.push(bin);
    }
    return { node: el('div', 'lb-pair', parts), typed: typed, first: from.value ? to : from };
  }

  function paint() {
    if (!view || !view.body.isConnected) return;
    var all = pairs();
    if (view.adding && client) all.push({ key: 'new', id: null, client: client.id, remote: '', local: '' });
    var next = {};
    var nodes = all.map(function (pair) {
      var signature = JSON.stringify(pair);
      var had = drawn[pair.key];
      // Drawn again only when it says something else, and never over what is being typed.
      next[pair.key] = had && (had.signature === signature || had.typed()) ? had : Object.assign(block(pair), { signature: signature });
      return next[pair.key].node;
    });
    drawn = next;
    var found = all.every(function (p) { return !p.gone && !p.unseen && !p.silent; });
    view.lead.textContent = (found ? 'mediaman can find finished downloads. ' : '') +
      'A pair is needed only where NZBGet and mediaman see one folder under different paths.';
    view.add.hidden = !client || view.adding;
    var same = view.list.children.length === nodes.length && nodes.every(function (n, i) { return view.list.children[i] === n; });
    if (!same) view.list.replaceChildren.apply(view.list, nodes);
  }

  F.register('paths', {
    title: function () { return 'Finished downloads'; },
    build: function (v) {
      view = v;
      drawn = {};
      v.adding = false;
      v.lead = el('p', 'gl-note');
      v.list = el('div', 'lb-pairs');
      v.add = el('button', 'gl-btn', 'Add a pair', { type: 'button' });
      v.add.addEventListener('click', function () {
        v.adding = true;
        paint();
        drawn['new'].first.focus({ preventScroll: true });
      });
      v.body.textContent = '';
      v.body.append(v.lead, v.list, v.add);
      v.add.hidden = true;
      read().then(paint);
    },
    sync: paint,
    leave: function (v) { view = null; v.built = false; }
  });

  F.finished = {
    read: read,
    wrong: function () { return pairs().some(function (p) { return p.gone || p.unseen; }); }
  };
})();
