/**
 * panel/downloading/home.js — under the posters of the Downloads page: the indexers, who goes
 * first, NZBGet and the folders films, TV and anime are filed into, each a row that opens its page.
 *
 * Load after core.js, summary.js and order.js.
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var W = MM.settings.downloadingWords;
  var KIND_ICONS = { movie: 'i-film', tv: 'i-tv', anime: 'i-star' };
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
    'September', 'October', 'November', 'December'];
  var SHOWN_INDEXERS = 6;

  var esc = D.esc;
  var ico = D.ico;
  var all = false;

  function shortDate(iso, today) {
    var at = String(iso).split('-').map(Number);
    return at[2] + ' ' + MONTHS[at[1] - 1] + (String(at[0]) === String(today).slice(0, 4) ? '' : ' ' + at[0]);
  }

  /* A row leads to a page; its value says what there is to know, in amber where it is trouble. */
  function row(to, tile, label, value, trouble) {
    return '<button type="button" class="yo-row" data-you-go="' + to + '">' + tile +
      '<span class="yo-row__label">' + esc(label) + '</span>' +
      (value ? '<span class="yo-row__value' + (trouble ? ' gl-amber' : '') + '">' + esc(value) + '</span>' : '') +
      ico('i-chevron-right') + '</button>';
  }

  function tileOf(inner) { return '<span class="yo-row__ico" aria-hidden="true">' + inner + '</span>'; }

  function addRow(to, label) {
    return '<button type="button" class="yo-row dl-add" data-you-go="' + to + '">' + tileOf(ico('i-plus')) +
      '<span class="yo-row__label">' + label + '</span></button>';
  }

  function indexerRow(i, data) {
    var line = W.indexerLine(i, data);
    var trouble = line[0] === 'bad' || line[0] === 'care';
    var value = trouble ? line[1] : !i.enabled ? 'Switched off'
      : i.expires_on ? 'Paid until ' + shortDate(i.expires_on, data.today) : '';
    var name = String(i.name);
    var letter = '<span class="yo-row__ico dl-letter" aria-hidden="true">' +
      esc(Array.from(name)[0] || '?').toUpperCase() + '</span>';
    return row('downloads/indexer-' + Number(i.id), letter, name, value, trouble);
  }

  function indexerRows(data) {
    var list = data.indexers.slice().sort(function (a, b) {
      return String(a.name).localeCompare(String(b.name)) || a.id - b.id;
    });
    var many = list.length > 8;
    // With many, those that need someone come first, so the fold cannot hide them.
    if (many) {
      var rank = { bad: 0, care: 1 };
      list.sort(function (a, b) {
        var x = rank[W.indexerLine(a, data)[0]];
        var y = rank[W.indexerLine(b, data)[0]];
        return (x === undefined ? 2 : x) - (y === undefined ? 2 : y);
      });
    }
    var cut = many && !all ? list.slice(0, SHOWN_INDEXERS) : list;
    return cut.map(function (i) { return indexerRow(i, data); }).join('') +
      (cut.length < list.length ? '<button type="button" class="yo-row" data-act="all"><span class="yo-row__label">Show all ' +
        list.length + '</span>' + ico('i-chevron-down') + '</button>' : '') +
      addRow('downloads/indexer-new', 'Add an indexer');
  }

  function orderRow(data) {
    if (data.indexers.length < 2) return '';
    return '<div class="yo-group">' + row('downloads/order', tileOf(ico('i-list')), 'Who goes first', D.order.answer(data)) + '</div>';
  }

  function nzbgetRow(data) {
    var client = data.nzbget;
    if (!client) return addRow('downloads/nzbget', 'Connect NZBGet');
    var line = W.nzbgetLine(data);
    var trouble = line[0] === 'bad' || line[0] === 'care';
    var mark = '<svg class="logo" aria-hidden="true" focusable="false"><use href="#logo-nzbget"/></svg>';
    return row('downloads/nzbget', tileOf(mark), 'NZBGet', trouble ? line[1] : line[0] === 'off' ? 'Switched off' : '', trouble);
  }

  function libraryRows(data) {
    var order = ['movie', 'tv', 'anime'];
    return (data.libraries || []).slice().sort(function (a, b) { return order.indexOf(a.kind) - order.indexOf(b.kind); })
      .map(function (library) {
        var line = W.libraryLine(library, data);
        var trouble = line[0] === 'bad' || line[0] === 'care';
        var value = library.state === 'no_folder' ? 'No folder yet' : line[1];
        return row('downloads/library-' + esc(library.kind), tileOf(ico(KIND_ICONS[library.kind] || 'i-film')),
          W.KINDS[library.kind] || library.kind, value, trouble);
      }).join('');
  }

  function html(data) {
    return '<h3 class="yo-group__head">Found on<button type="button" class="gl-link" data-changes data-act="check:all">Check now</button></h3>' +
      '<div class="yo-group">' + indexerRows(data) + '</div>' + orderRow(data) +
      '<h3 class="yo-group__head">Downloaded by</h3><div class="yo-group">' + nzbgetRow(data) + '</div>' +
      '<h3 class="yo-group__head">Filed into</h3><div class="yo-group">' + libraryRows(data) + '</div>';
  }

  function paint(v) {
    var note = v.root.querySelector('[data-note]');
    var said = D.summary(D.data);
    var key = said ? said.title + '|' + said.text : '';
    if (note.dlKey !== key) {
      note.dlKey = key;
      note.replaceChildren.apply(note, said ? [MM.parts.note(Object.assign({ tone: 'line' }, said))] : []);
    }
    D.put(v.root.querySelector('[data-rows]'), html(D.data));
  }

  D.register('home', {
    draw: function (v) {
      v.root.innerHTML = '<div data-note></div><div data-rows></div>';
      paint(v);
    },
    redraw: paint,
    press: function (v, button) {
      if (button.getAttribute('data-act') !== 'all') return;
      all = true;
      paint(v);
      var rows = v.root.querySelectorAll('[data-you-go]');
      if (rows[SHOWN_INDEXERS]) rows[SHOWN_INDEXERS].focus({ preventScroll: true });
    }
  });
})();
