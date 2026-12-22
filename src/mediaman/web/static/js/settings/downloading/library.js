/**
 * settings/downloading/library.js — one kind of library's view: its folder, the category NZBGet
 * files into it as NZBGet names it, and whether one can be filed from there.
 *
 * Load after indexer.js, whose D.sub draws its answer, fields and presses.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  var C = MM.settings.downloadingConnect;
  var S = D.sub;
  var BASE = 'settings/downloading';
  var WHY = 'Your password makes sure nobody else can change where your downloads go.';
  var WORDS = { movie: 'films', tv: 'TV', anime: 'anime' };
  var COPIED_MS = 1300;

  var esc = D.esc;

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

  /* NZBGet has no category for it: what adding one does is said before it is done. */
  function missing(a, p, word) {
    var can = !!(D.data.nzbget && D.data.nzbget.can_add_categories);
    var add = a.acts.filter(function (act) { return act[0].indexOf('cats:') === 0; })[0];
    var several = (p.kinds || []).length > 1;
    a.title = 'NZBGet has no place for ' + word;
    a.text = ['It needs a category, so it knows where to put the files. ' +
      (can ? 'mediaman can add it' + (several ? ', with the others that are missing' : '') + ', or you can, as below.' : 'Add it in NZBGet, as below.'),
      can ? (several ? 'Adding them' : 'Adding it') + ' writes NZBGet’s settings and restarts NZBGet.' : ''];
    a.acts = can && add ? [add, ['check:nzbget', 'Check again', 'ghost']] : [['check:nzbget', 'Check again', 'primary']];
  }

  function answer(v) {
    var lib = libraryOf(v.arg);
    var word = WORDS[v.arg];
    v.lead = null;
    if (!lib) return null;
    if (lib.state === 'no_folder') {
      return { key: 'none', tone: 'off', title: 'No folder for ' + word + ' yet', text: ['Until you choose one, none of it is downloaded.'] };
    }
    if (lib.state === 'with_tv') {
      return { key: 'with_tv', tone: 'off', title: 'Anime goes with TV', text: ['With no folder of its own, anime is filed with TV.'] };
    }
    if (S.refused(v)) return S.refusedAnswer(v, ', as below.');
    var p = troubleOf(v.arg);
    if (p) {
      var a = S.fromProblem(v, ownOf(p, v.arg));
      // Its dot says what its row in the list says.
      a.tone = W.libraryLine(lib, D.data)[0] === 'bad' ? 'bad' : 'care';
      // The way there is this page.
      a.acts = a.acts.filter(function (act) { return act[0].indexOf('go:' + BASE + '/library-') !== 0; });
      if (p.code === 'category_missing') missing(a, p, word);
      return a;
    }
    if (lib.state === 'slow') {
      return {
        key: 'slow', tone: 'care', title: 'It works, but slowly', side: ['check:nzbget', 'Check again'],
        text: ['NZBGet puts ' + (v.arg === 'movie' ? 'films' : 'episodes') +
          ' on another disk, so each one is copied across. With the folder below they would be moved in an instant.']
      };
    }
    if (lib.state !== 'ok') return null;
    return {
      key: v.fresh ? 'fresh' : 'ok', tone: 'ok', title: 'Working', side: ['check:nzbget', 'Check now'],
      text: [(v.fresh ? 'Checked just now. ' : '') + 'mediaman can file from here in an instant.']
    };
  }

  function copyRow(label, text) {
    return '<div class="setg-row dlgf-copy"><div><div class="setg-row-sub">' + label + '</div><code>' + esc(text) + '</code></div>' +
      '<div><button type="button" class="btn-test" data-act="copy" data-text="' + esc(text) + '" aria-label="Copy ' +
      label + '">Copy</button></div></div>';
  }

  function cardsHtml(v, lib) {
    var folder = lib.folder ? '<span class="dlgf-any">' + esc(lib.folder) + (lib.more ? ' and ' + lib.more + ' more' : '') + '</span>'
      : 'Not chosen yet.';
    var html = S.card('', '', S.row('Library folder', folder,
      '<button type="button" class="btn-test" data-you-go="settings/files">' + (lib.folder ? 'Change' : 'Choose') + '</button>'));
    if (!lib.folder) return html;
    html += S.card('In NZBGet', lib.state === 'category_missing' || v.refused
      ? 'Under Settings, Categories, add one with this name and DestDir. Then save there, and reload NZBGet.'
      : lib.state === 'unknown' ? 'What mediaman looks for there.' : 'How NZBGet is set up for it.',
    copyRow('Name', lib.category) + copyRow('DestDir', lib.dest_dir));
    if (!D.data.nzbget) return html;
    var id = 'dlgf-lib-' + lib.kind;
    return html + '<details class="setg-card dlgf-other"><summary><span class="dlgf-other__t"><b>Use another category</b>' +
      '<small>If you already have one in NZBGet.</small></span>' + D.ico('i-chevron-down') + '</summary><div class="dlgf-flds dlgf-pad">' +
      S.field(id, 'Category', S.input(id, 'cat', lib.category, ' maxlength="200"'), 'Empty means mediaman’s own.') + '</div></details>';
  }

  function shownOf(v, lib) {
    return JSON.stringify([lib.folder, lib.more, lib.category, lib.dest_dir, lib.state, D.data.nzbget && D.data.nzbget.id, !!v.refused]);
  }

  function refusal(message) { return new MM.api.APIError('invalid', message, 422, null, { message: message }); }

  function save(v, values) {
    if (values.cat === v.base.cat) return Promise.resolve();
    var body = {};
    body['category_' + v.arg] = values.cat;
    return D.act(function () { return MM.api.put('/api/engine/clients/' + D.data.nzbget.id, body); }, { title: 'Save the category?', descText: WHY })
      .then(function () {
        return function () { S.check(v, { what: 'nzbget' }); };
      }, function (err) {
        var no = C.refusal(err);
        if (!no) throw err;
        S.refuse(v.body.querySelector('[data-f="cat"]'), no.text);
        throw refusal(no.text);
      });
  }

  function cards(v) {
    var lib = libraryOf(v.arg);
    var box = v.body.querySelector('[data-cards]');
    var open = box.querySelector('details');
    var unfolded = open && open.open;
    var had = box.contains(document.activeElement) && document.activeElement.getAttribute('data-f');
    box.innerHTML = cardsHtml(v, lib);
    v.shownOf = shownOf(v, lib);
    if (unfolded) box.querySelector('details').open = true;
    var input = box.querySelector('[data-f="cat"]');
    if (!input) {
      D.drop();
      v.changed = null;
      return;
    }
    if (had) input.focus({ preventScroll: true });
    function read() { return { cat: input.value.trim() }; }
    v.changed = D.edit(v, { read: read, save: function (values) { return save(v, values); } });
    v.base = read();
  }

  /* A page over plain http has no clipboard API: a selected textarea is copied instead. */
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    return new Promise(function (resolve, reject) {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.className = 'sr-only';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      ta.remove();
      if (ok) resolve(); else reject(new Error('copy failed'));
    });
  }

  function copy(v, button) {
    copyText(button.getAttribute('data-text')).then(function () {
      // As wide as it was, so the row does not move for a tick.
      button.style.minWidth = button.offsetWidth + 'px';
      button.innerHTML = D.ico('i-check');
      v.body.querySelector('[data-say]').textContent = 'Copied';
      button.focus({ preventScroll: true });
      setTimeout(function () { button.textContent = 'Copy'; }, COPIED_MS);
    }, function () {
      window.UIFeedback.error('Couldn’t copy. Select the text and copy it.');
    });
  }

  D.register('library', {
    title: function (v) { return W.KINDS[v.arg] || 'Library'; },
    exists: function (v) { return !!libraryOf(v.arg); },
    draw: function (v) {
      v.tried = {};
      v.body.innerHTML = '<div class="setg-block dlg dlgf">' + D.head(v) + '<div class="dlg-now dlgf-own" data-own hidden></div>' +
        '<div data-cards></div><p class="sr-only" role="status" data-say></p></div>';
      v.answer = function () { return answer(v); };
      v.press = function (verb, arg, button) {
        if (verb === 'copy') copy(v, button);
      };
      S.wire(v);
      cards(v);
      S.paint(v);
    },
    redraw: function (v, why) {
      if (why === 'saved' || why === 'discard' || !D.isDirty() && v.shownOf !== shownOf(v, libraryOf(v.arg))) cards(v);
      S.paint(v);
    }
  });
})();
