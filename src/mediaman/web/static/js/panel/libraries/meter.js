/**
 * panel/libraries/meter.js — the qualities under their plain names (core/quality-words.js), each a
 * step of the lists Lowest, Highest and Good enough at.
 *
 * A step can stand for several of the server's qualities. Rules keep the exact one they have while
 * they stay on its step, so an imported value is never rewritten by a look.
 *
 *   F.qualityName(name)           the plain words for one of the server's qualities
 *   F.bars                        the steps of a list of qualities, and the changes of rules on them
 */
(function () {
  'use strict';

  var F = window.MM.panel.libraries;
  var words = window.MM.quality;
  var FIELDS = ['min_quality', 'cutoff_quality', 'max_quality'];

  /* The steps of *list* (worst first): {label, group, names}. */
  function of(list) {
    var out = [];
    list.forEach(function (q) {
      var label = words.name(q.name);
      var last = out[out.length - 1];
      if (last && last.label === label) last.names.push(q.name);
      else out.push({ label: label, group: words.group(q.name), names: [q.name] });
    });
    return out;
  }

  function index(bars, name) {
    for (var i = 0; i < bars.length; i++) if (bars[i].names.indexOf(name) !== -1) return i;
    return 0;
  }

  /* The quality a step stands for when the rules are moved onto it. */
  function nameOf(bar, lowest) {
    var web = bar.names.filter(function (n) { return n.indexOf('WEBDL-') === 0; })[0];
    return web || bar.names[lowest ? 0 : bar.names.length - 1];
  }

  /* The changes that put *rules* on the steps *at* = [lowest, good enough, highest]. */
  function place(rules, list, at) {
    var bars = of(list);
    var tier = {};
    list.forEach(function (q) { tier[q.name] = q.tier; });
    var names = FIELDS.map(function (field, k) {
      return index(bars, rules[field]) === at[k] ? rules[field] : nameOf(bars[at[k]], k === 0);
    });
    if (tier[names[1]] > tier[names[2]]) names[1] = names[2];
    else if (tier[names[1]] < tier[names[0]]) names[1] = names[0];
    var patch = {};
    FIELDS.forEach(function (field, k) { if (names[k] !== rules[field]) patch[field] = names[k]; });
    return patch;
  }

  function places(rules, bars) {
    return FIELDS.map(function (field) { return index(bars, rules[field]); });
  }

  /* The changes of moving *field* to step *i*. */
  function move(rules, list, field, i) {
    var bars = of(list);
    var at = places(rules, bars);
    var onTop = at[1] === at[2];
    i = Math.max(0, Math.min(bars.length - 1, i));
    if (field === 'min_quality') {
      at[0] = Math.min(i, at[2]);
      at[1] = Math.max(at[1], at[0]);
    } else if (field === 'max_quality') {
      at[2] = Math.max(i, at[0]);
      at[1] = onTop ? at[2] : Math.min(at[1], at[2]);
    } else at[1] = Math.max(at[0], Math.min(at[2], i));
    return place(rules, list, at);
  }

  function pick(rules, list, id) {
    var chosen = words.picks.filter(function (p) { return p.id === id; })[0];
    return place(rules, list, places(chosen, of(list)));
  }

  F.qualityName = words.name;
  F.bars = { of: of, index: index, picks: words.picks, pick: pick, pickOf: words.pickOf, move: move, word: words.word };
})();
