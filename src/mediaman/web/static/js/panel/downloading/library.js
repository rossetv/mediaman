/**
 * panel/downloading/library.js — one kind of library's page: how filing into it stands, its
 * folder, the category NZBGet files into it as NZBGet names it, and, behind More, another
 * category.
 *
 * Load after indexer.js, whose D.fromProblem makes a problem's lead.
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var W = MM.settings.downloadingWords;
  var el = MM.dom.el;
  var WORDS = { movie: 'films', tv: 'TV', anime: 'anime' };

  function libraryOf(kind) {
    return ((D.data && D.data.libraries) || []).filter(function (l) { return l.kind === kind; })[0] || null;
  }

  function troubleOf(kind) {
    return (D.data.problems || []).filter(function (p) {
      return (p.about === 'library' || p.about === 'folder') && p.code !== 'no_folders' && (p.kinds || []).indexOf(kind) !== -1;
    })[0];
  }

  /* A problem of several libraries as this one's page tells it: its own folders only. */
  function ownOf(p, kind) {
    var own = (p.folders || []).filter(function (f) { return f[0] === kind; });
    return own.length ? Object.assign({}, p, { kinds: [kind], folders: own, path: own[0][1] }) : p;
  }

  function answer(v) {
    var lib = libraryOf(v.arg);
    var test = D.data.nzbget ? { what: 'nzbget' } : null;
    if (lib.state === 'no_folder') {
      return { key: 'none', title: 'No folder for ' + WORDS[v.arg] + ' yet', text: ['Until you choose one, none of it is downloaded.'] };
    }
    if (lib.state === 'with_tv') {
      return { key: 'with_tv', title: 'Anime goes with TV', text: ['With no folder of its own, anime is filed with TV.'] };
    }
    var p = troubleOf(v.arg);
    if (p) {
      var a = D.fromProblem(v, ownOf(p, v.arg));
      a.tone = W.libraryLine(lib, D.data)[0] === 'bad' ? 'bad' : 'care';
      // The way there is this page, and Test stands beside the title.
      a.acts = a.acts.filter(function (act) { return act[0].indexOf('go:settings/downloading/library-') !== 0 && act[0] !== 'check:nzbget'; });
      a.test = test;
      return a;
    }
    var what = v.arg === 'movie' ? 'films' : 'episodes';
    if (lib.state === 'slow') {
      return {
        key: 'slow', tone: 'care', title: 'It works, but slowly', test: test,
        text: ['NZBGet puts ' + what + ' on another disk, so each one is copied across. With the folder below they would be moved in an instant.']
      };
    }
    if (lib.state !== 'ok') return null;
    return { key: 'ok', title: 'Working', text: ['New ' + what + ' are filed in an instant.'], test: test };
  }

  function copyRow(label, text) {
    return D.row(label, el('span', 'dl-path', text), el('button', 'gl-btn', 'Copy',
      { type: 'button', 'data-act': 'copy', 'data-text': text, 'aria-label': 'Copy ' + label.toLowerCase() }));
  }

  function category(lib) {
    var key = 'category_' + lib.kind;
    var client = D.data.nzbget;
    var was = client[key] || '';
    var control = D.field('cat', 'Category', was, function (typed) {
      typed = typed.trim();
      control.el.querySelector('input').removeAttribute('data-typed');
      if (typed === was) return;
      function put(value) {
        var body = {};
        body[key] = value;
        return function () {
          return MM.api.put('/api/engine/clients/' + client.id, body).then(function (got) {
            // Saved, whatever becomes of the check.
            return MM.api.post('/api/engine/downloading/check', { what: 'nzbget' }).catch(function () {}).then(function () { return got; });
          });
        };
      }
      function read(data) { return (data.nzbget || {})[key] || ''; }
      D.save({
        send: put(typed), back: function (held) { return put(held)(); },
        control: control, was: was, read: read, still: true,
        ask: function (data) { return read(data) === typed; }
      });
    });
    control.el.querySelector('input').placeholder = lib.category;
    control.el.querySelector('input').maxLength = 200;
    return D.row('Use another category', 'If you already have one in NZBGet.', control.el);
  }

  function shownOf(lib) {
    return JSON.stringify([lib.folder, lib.more, lib.category, lib.dest_dir, lib.state, D.data.nzbget && D.data.nzbget.id,
      D.data.nzbget && D.data.nzbget['category_' + lib.kind]]);
  }

  function cards(v) {
    var lib = libraryOf(v.arg);
    var box = v.root.querySelector('[data-cards]');
    var fold = box.querySelector('.gl-fold');
    var open = !!fold && fold.classList.contains('is-open');
    var had = box.contains(document.activeElement) && document.activeElement.getAttribute('data-f');
    var folder = el('span', 'dl-path', lib.folder ? lib.folder + (lib.more ? ' and ' + lib.more + ' more' : '') : 'Not chosen yet.');
    var parts = [D.box([D.row('Library folder', folder, el('button', 'gl-btn', lib.folder ? 'Change' : 'Choose',
      { type: 'button', 'data-you-go': 'settings/libraries' }))])];
    if (lib.folder) {
      parts.push(D.heading('In NZBGet'));
      parts.push(D.box([copyRow('Category', lib.category), copyRow('Folder', lib.dest_dir)]));
      if (lib.state === 'category_missing') {
        parts.push(el('p', 'dl-help', 'Under Settings, Categories in NZBGet, add one with this name and DestDir. Then save there, and reload NZBGet.'));
      }
      if (D.data.nzbget) parts = parts.concat(D.more([D.box([category(lib)])], open));
    }
    box.replaceChildren.apply(box, parts);
    v.shownOf = shownOf(lib);
    if (had) {
      var back = box.querySelector('[data-f="' + had + '"]');
      if (back) back.focus({ preventScroll: true });
    }
  }

  D.register('library', {
    title: function (v) { return W.KINDS[v.arg] || 'Library'; },
    exists: function (v) { return !!libraryOf(v.arg); },
    draw: function (v) {
      v.root.innerHTML = '<div data-own></div><div data-cards></div><p class="sr-only" role="status" data-say></p>';
      D.lead(v.root.querySelector('[data-own]'), answer(v));
      cards(v);
    },
    redraw: function (v) {
      D.lead(v.root.querySelector('[data-own]'), answer(v));
      var box = v.root.querySelector('[data-cards]');
      if (v.shownOf !== shownOf(libraryOf(v.arg)) && !D.typed(box)) cards(v);
    },
    press: function (v, button) {
      if (button.getAttribute('data-act') !== 'copy') return;
      MM.dom.copyText(button.getAttribute('data-text')).then(function () {
        MM.parts.say('Copied.');
        v.root.querySelector('[data-say]').textContent = 'Copied';
      }, function () {
        MM.parts.say('Couldn’t copy. Select the text and copy it.', { error: true });
      });
    }
  });
})();
