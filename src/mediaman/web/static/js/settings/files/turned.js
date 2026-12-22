/**
 * settings/files/turned.js — Turned down lately: the copies the quality rules refused, each with
 * the rule that did it and the way to that rule.
 */
(function () {
  'use strict';

  var F = MM.settings.files;
  var API = '/api/engine/turned-down';

  var view = null;
  var items = null;
  var failed = false;

  /* The rules that judged it: the title's own where it has some, else its library's. */
  function judge(item) {
    if (item.profile_id !== null) {
      var profile = F.profile(item.profile_id);
      return profile ? { who: F.rules.label(profile), path: 'rules-' + profile.id } : { who: 'this title', path: null };
    }
    return item.library === null ? { who: 'this title', path: null }
      : { who: F.libraryName(item.library), path: 'library-' + item.library };
  }

  function why(item, who) {
    var words = {
      lo: 'Below the lowest for ' + who,
      hi: 'Better than the highest for ' + who,
      dv: 'It has Dolby Vision, which is off for ' + who,
      terms: 'Its name has a refused word' + (item.word ? ': “' + item.word + '”' : ''),
      language: 'It isn’t in the language ' + who + ' asks for',
      small: 'Smaller than the smallest file for ' + who,
      big: 'Bigger than the largest file for ' + who
    };
    return Object.prototype.hasOwnProperty.call(words, item.rule) ? words[item.rule] : 'The rules for ' + who + ' don’t take it';
  }

  function which(item) {
    if (item.kind === 'movie') return item.year || '';
    if (item.season === null) return '';
    return item.episode === null ? 'Season ' + item.season : 'S' + item.season + ' E' + item.episode;
  }

  function day(at) {
    var then = new Date(at);
    var today = new Date();
    var gap = Math.round((new Date(today.getFullYear(), today.getMonth(), today.getDate()) -
      new Date(then.getFullYear(), then.getMonth(), then.getDate())) / 86400000);
    if (gap <= 0) return 'Today';
    return gap === 1 ? 'Yesterday' : then.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });
  }

  function rowHtml(item) {
    var rules = judge(item);
    var path = rules.path && 'settings/files/turned/' + rules.path;
    var copy = F.qualityName(item.quality) + (item.size_bytes ? ', ' + MM.settings.rows.bytes(item.size_bytes) : '');
    var inner = F.poster(item.title) + '<span class="yo-row__label"><span class="stxl-name">' + F.esc(item.title) +
      ' <span class="stxl-y">' + F.esc(which(item)) + '</span></span><span class="yo-row__sub">' + F.esc(copy) +
      '</span><span class="yo-row__sub stxl-why">' + F.esc(why(item, rules.who)) + '</span></span>';
    return path
      ? '<button type="button" class="yo-row stxl-td" data-rules="' + F.esc(path) + '" data-rule="' + F.esc(item.rule) + '">' +
        inner + F.ico('i-chevron-right', 'yo-row__chev') + '</button>'
      : '<div class="yo-row stxl-td">' + inner + '</div>';
  }

  function paint() {
    var v = view;
    if (!v) return;
    if (failed || !items) {
      v.body.innerHTML = F.listWaiting(v, failed);
      return;
    }
    var days = [];
    items.forEach(function (item) {
      var name = day(item.at);
      var last = days[days.length - 1];
      if (!last || last.name !== name) days.push(last = { name: name, rows: '' });
      last.rows += rowHtml(item);
    });
    var at = v.el.scrollTop;
    v.body.innerHTML = '<div class="setg-block">' + F.head(v, items.length ? 'Open one to see the rule that did it.' : '') +
      (items.length ? days.map(function (d) {
        return '<h3 class="yo-group__head stxl-day">' + d.name + '</h3><div class="yo-group stxl-group">' + d.rows + '</div>';
      }).join('') : '<div class="setg-card"><div class="tv-empty"><b>Nothing turned down lately</b>' +
        'Copies mediaman didn’t take are listed here for two weeks.</div></div>') + '</div>';
    v.el.scrollTop = at;
  }

  function read() {
    failed = false;
    paint();
    MM.api.get(API).then(function (got) {
      items = got.items;
      paint();
    }, function () {
      failed = !items;
      paint();
    });
  }

  F.register('turned', {
    title: function () { return 'Turned down lately'; },
    draw: function (v) {
      view = v;
      items = null;
      v.body.addEventListener('click', function (e) {
        var row = e.target.closest('[data-rules]');
        if (e.target.closest('[data-again]')) read();
        if (!row) return;
        // Back comes to the row that was opened, not to the first that leads to the same rules.
        var was = v.body.querySelector('[data-you-from]');
        if (was) was.removeAttribute('data-you-from');
        row.setAttribute('data-you-from', row.getAttribute('data-rules'));
        F.open(row.getAttribute('data-rules'), { rule: row.getAttribute('data-rule') });
      });
      read();
    },
    // A save changes what the rules would take.
    redraw: function (v, reason) { if (reason === 'saved') read(); },
    gone: function () { view = null; }
  });
})();
