/**
 * panel/downloading/order.js — "Who goes first": the indexers as places, the highest first; those
 * that share a place take turns. A row is dragged to another place, or pressed for the same moves
 * as words. Each change saves itself and offers Undo.
 *
 * An order is a list of places, each a list of indexer ids. D.order.answer(data) is what the row
 * that leads here says.
 *
 * Load after core.js.
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var URL_ORDER = '/api/engine/indexers/order';
  var TOP_LINE = 'Every indexer is searched. When several have the same release, ';

  var esc = D.esc;
  var pending = null; // the order not yet known to be saved
  var held = null; // the id of the row being dragged

  /* ── Orders ── */

  function byName(a, b) { return String(a.name).localeCompare(String(b.name)) || a.id - b.id; }

  function rowOf(data, id) { return data.indexers.filter(function (i) { return i.id === id; })[0]; }

  function nameOf(data, id) { var row = rowOf(data, id); return row ? String(row.name) : ''; }

  function levelsOf(indexers) {
    var levels = [];
    indexers.slice().sort(function (a, b) { return a.priority - b.priority || byName(a, b); }).forEach(function (row, i, all) {
      if (!i || row.priority !== all[i - 1].priority) levels.push([]);
      levels[levels.length - 1].push(row.id);
    });
    return levels;
  }

  /* *levels* as it stands for the indexers there are now: one gone is left out, a new one goes
     last, or with the rest where all are level. */
  function fit(levels, indexers) {
    var here = indexers.map(function (i) { return i.id; });
    var seen = [];
    var out = levels.map(function (level) {
      return level.filter(function (id) {
        if (here.indexOf(id) < 0) return false;
        seen.push(id);
        return true;
      });
    }).filter(function (level) { return level.length; });
    var fresh = here.filter(function (id) { return seen.indexOf(id) < 0; });
    if (!fresh.length) return out;
    if (out.length === 1) return [out[0].concat(fresh)];
    return out.concat([fresh]);
  }

  function same(a, b) {
    function plain(levels) {
      return JSON.stringify(levels.map(function (level) { return level.slice().sort(function (x, y) { return x - y; }); }));
    }
    return plain(a) === plain(b);
  }

  function placeOf(levels, id) {
    for (var i = 0; i < levels.length; i++) if (levels[i].indexOf(id) >= 0) return i;
    return -1;
  }

  /* *id* taken to `{join: place}` or `{gap: n}`, a place of its own before the nth. */
  function move(levels, id, to) {
    var out = levels.map(function (level) { return level.filter(function (x) { return x !== id; }); });
    if (to.join !== undefined) out[to.join].push(id);
    else out.splice(to.gap, 0, [id]);
    return out.filter(function (level) { return level.length; });
  }

  /* The order after one step of the menu, or null where that step is not there. */
  function step(levels, id, how) {
    var at = placeOf(levels, id);
    var alone = levels[at].length === 1;
    var last = levels.length - 1;
    var to = null;
    if (how === 'up') to = !alone ? { gap: at } : at > 0 ? { join: at - 1 } : null;
    else if (how === 'down') to = !alone ? { gap: at + 1 } : at < last ? { join: at + 1 } : null;
    else if (how === 'first') to = alone && at === 0 ? null : { gap: 0 };
    else to = alone && at === last ? null : { gap: last + 1 };
    return to && move(levels, id, to);
  }

  function levelsNow() { return pending ? fit(pending, D.data.indexers) : levelsOf(D.data.indexers); }

  /* ── Words ── */

  function short(name) { return name.length > 28 ? name.slice(0, 26) + '…' : name; }

  function others(data, ids, id) {
    var names = ids.filter(function (x) { return x !== id; })
      .map(function (x) { return nameOf(data, x); }).sort(function (a, b) { return a.localeCompare(b); });
    return names.length > 2 ? names.length + ' others' : D.join(names.map(short));
  }

  function ordinal(n) {
    var tail = n % 100 > 10 && n % 100 < 14 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] || 'th';
    return n + tail;
  }

  function stepName(data, after, id) {
    var at = placeOf(after, id);
    return after[at].length > 1 ? 'take turns with ' + others(data, after[at], id) : ordinal(at + 1) + ', on its own';
  }

  /* The answer in the row that leads here. */
  function answer(data) {
    var levels = pending ? fit(pending, data.indexers) : levelsOf(data.indexers);
    // One switched off is not asked, so it is not named as going first.
    var off = data.indexers.filter(function (i) { return !i.enabled; }).map(function (i) { return i.id; });
    var on = levels.map(function (ids) { return ids.filter(function (id) { return off.indexOf(id) < 0; }); })
      .filter(function (ids) { return ids.length; });
    if (!on.length) return 'All switched off';
    if (on.length === 1 && on[0].length === 1) return 'Only ' + short(nameOf(data, on[0][0])) + ' is on';
    if (levels.length < 2) return 'All take turns';
    var top = on[0];
    if (top.length === 1) {
      var allAlone = on.every(function (ids) { return ids.length === 1; });
      return allAlone && on.length > 2 ? 'One after another' : short(nameOf(data, top[0])) + ' first';
    }
    return (top.length > 2 ? top.length + ' take turns first' : others(data, top, null) + ' first, taking turns');
  }

  function topLine(levels) {
    var shared = levels.length === 1 && levels[0].length > 1;
    return TOP_LINE + (shared ? 'the one with the most of its day left hands it over' : 'the first here hands it over') +
      ', or the next if it can’t. <span class="or-wide">Drag one, or press it.</span><span class="or-phone">Press one.</span>';
  }

  /* ── Saving ── */

  function send(levels) {
    return MM.api.put(URL_ORDER, { levels: levels }).catch(function (err) {
      if (err && err.status === 409) return D.reload().then(function () { throw err; });
      throw err;
    });
  }

  function change(levels, moved) {
    var from = levelsNow();
    if (same(from, levels)) return;
    pending = levels;
    D.render();
    var button = document.querySelector('[data-downloading] [data-id="' + moved + '"]');
    if (button) button.focus({ preventScroll: true });
    D.save({
      send: function () { return send(levels).then(function (got) { if (pending === levels) pending = null; return got; }); },
      back: function () {
        pending = null;
        return MM.api.get('/api/engine/downloading').then(function (data) {
          if (same(levelsOf(data.indexers), fit(levels, data.indexers))) return send(from);
          D.paint(data);
          return MM.save.CHANGED;
        });
      },
      said: 'The order is saved.',
      revert: function () { if (pending === levels) pending = null; },
      ask: function (data) {
        var is = same(levelsOf(data.indexers), levels);
        if (pending === levels) pending = null;
        return is;
      }
    });
  }

  /* ── Drawing ── */

  function rowHtml(data, levels, row, n) {
    var off = !row.enabled;
    var place = levels[n].length > 1 ? 'takes turns' : ordinal(n + 1);
    return '<button type="button" class="gl-row" draggable="true" data-changes data-act="row" data-id="' + Number(row.id) +
      '" aria-haspopup="menu" aria-label="' + esc(row.name + ', ' + place + (off ? ', switched off' : '') + '. Change place') +
      '"><span class="yo-row__ico dl-letter" aria-hidden="true">' + esc(Array.from(String(row.name))[0] || '?').toUpperCase() +
      '</span><span class="gl-row__t">' + esc(row.name) + (off ? '<small>Switched off</small>' : '') +
      '</span><i class="or-grip" aria-hidden="true"></i></button>';
  }

  function title(levels, i) {
    if (levels.length < 2) return 'All take turns';
    return (i ? 'Then' : 'First') + (levels[i].length > 1 ? ', in turns' : '');
  }

  function boardHtml(data) {
    var levels = levelsNow();
    var cards = levels.map(function (ids, i) {
      var rows = data.indexers.filter(function (row) { return ids.indexOf(row.id) >= 0; }).sort(byName);
      return '<h3 class="gl-title">' + title(levels, i) + '</h3><div class="gl-group" data-to="' + i + '">' +
        rows.map(function (row) { return rowHtml(data, levels, row, i); }).join('') + '</div>';
    }).join('');
    return '<div class="or-place" data-to="first">Drag one here to go first</div>' + cards +
      '<div class="or-place" data-to="last">Drag one here to go last</div>';
  }

  function paint(v) {
    var data = D.data;
    var lead = v.root.querySelector('[data-line]');
    D.put(lead, data.indexers.length > 1 ? topLine(levelsNow()) : 'With one indexer there is no order to have.');
    D.put(v.root.querySelector('#or'), data.indexers.length > 1 ? boardHtml(data) : '');
  }

  function menu(button) {
    var id = Number(button.getAttribute('data-id'));
    var levels = levelsNow();
    var taken = [];
    // First and last come before a step, so that a step saying the same is left out.
    var items = [['first', 'Goes first', 'i-arrow-up'], ['last', 'Goes last', 'i-arrow-down'],
      ['up', 'Up', 'i-arrow-up'], ['down', 'Down', 'i-arrow-down']].map(function (entry) {
      var after = step(levels, id, entry[0]);
      if (!after || taken.some(function (t) { return same(t, after); })) return null;
      taken.push(after);
      var label = entry[0] === 'up' || entry[0] === 'down' ? entry[1] + ': ' + stepName(D.data, after, id) : entry[1];
      return { value: entry[0], label: label, icon: entry[2], changes: true };
    }).filter(Boolean);
    if (levels.length > 1) items.push({ value: 'all', label: 'Let all take turns', icon: 'i-rotate-right', changes: true });
    if (!items.length) return;
    MM.parts.menu(button, items, null, function (how) {
      if (how === 'all') change([D.data.indexers.map(function (i) { return i.id; })], id);
      else change(step(levelsNow(), id, how), id);
    });
  }

  /* A row dropped on a card joins it; before the first or after the last it has a place of its own. */
  function drop(to) {
    var levels = levelsNow();
    var target = to === 'first' ? { gap: 0 } : to === 'last' ? { gap: levels.length } : { join: Number(to) };
    if (target.join !== undefined && levels[target.join].indexOf(held) >= 0) return;
    change(move(levels, held, target), held);
  }

  function wire(board) {
    function over(node) {
      Array.prototype.forEach.call(board.querySelectorAll('.is-over'), function (n) {
        if (n !== node) n.classList.remove('is-over');
      });
    }
    board.addEventListener('dragstart', function (e) {
      var row = e.target.closest('[data-id]');
      // While mediaman does not answer the handle is out of use, which a drag does not notice.
      if (!row || row.getAttribute('aria-disabled') === 'true') { e.preventDefault(); return; }
      held = Number(row.getAttribute('data-id'));
      e.dataTransfer.setData('text/plain', String(held));
      e.dataTransfer.effectAllowed = 'move';
      setTimeout(function () { board.classList.add('is-held'); }, 0);
    });
    board.addEventListener('dragover', function (e) {
      var to = e.target.closest('[data-to]');
      over(to);
      if (to && held !== null) {
        e.preventDefault();
        to.classList.add('is-over');
      }
    });
    board.addEventListener('drop', function (e) {
      var to = e.target.closest('[data-to]');
      if (!to || held === null) return;
      e.preventDefault();
      drop(to.getAttribute('data-to'));
    });
    board.addEventListener('dragend', function () {
      held = null;
      board.classList.remove('is-held');
      over(null);
    });
  }

  D.order = { answer: answer };

  D.register('order', {
    title: function () { return 'Who goes first'; },
    draw: function (v) {
      v.root.innerHTML = '<div class="gl-lead"><p data-line></p></div><div id="or"></div>';
      wire(v.root.querySelector('#or'));
      paint(v);
    },
    redraw: function (v) { if (held === null) paint(v); },
    press: function (v, button) {
      if (button.getAttribute('data-act') === 'row') menu(button);
    }
  });
})();
