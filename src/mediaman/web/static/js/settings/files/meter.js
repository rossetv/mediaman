/**
 * settings/files/meter.js — the qualities as the page draws them: their plain names, a bar for
 * each name, the four quick choices and the picture of a range that can be dragged.
 *
 * A bar can stand for several of the server's qualities. Rules keep the exact one they have
 * while their grip stays on its bar, so an imported value is never rewritten by a look.
 *
 *   F.qualityName(name)           the plain words for one of the server's qualities
 *   F.bars                        the bars of a list of qualities, and the changes of rules on them
 *   F.meter({list, rules(), change(patch)}) → {el, sync}
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var CINEMA = ['Filmed in a cinema', 'SD'];
  var NAMES = {
    'WORKPRINT': CINEMA, 'CAM': CINEMA, 'TELESYNC': CINEMA, 'TELECINE': CINEMA, 'REGIONAL': CINEMA, 'DVDSCR': CINEMA,
    'SDTV': ['SD TV recording', 'SD'],
    'WEBRip-480p': ['480p streaming', 'SD'], 'WEBDL-480p': ['480p streaming', 'SD'],
    'DVD': ['DVD', 'SD'],
    'DVD-R': ['DVD, untouched', 'SD'],
    'Bluray-480p': ['480p Blu-ray', 'SD'],
    'Bluray-576p': ['576p Blu-ray', 'SD'],
    'HDTV-720p': ['720p TV recording', '720p'],
    'WEBRip-720p': ['720p streaming', '720p'], 'WEBDL-720p': ['720p streaming', '720p'],
    'Bluray-720p': ['720p Blu-ray', '720p'],
    'HDTV-1080p': ['1080p TV recording', '1080p'],
    'WEBRip-1080p': ['1080p streaming', '1080p'], 'WEBDL-1080p': ['1080p streaming', '1080p'],
    'Bluray-1080p': ['1080p Blu-ray', '1080p'],
    'Remux-1080p': ['1080p untouched', '1080p'],
    'HDTV-2160p': ['4K TV recording', '4K'],
    'WEBRip-2160p': ['4K streaming', '4K'], 'WEBDL-2160p': ['4K streaming', '4K'],
    'Bluray-2160p': ['4K Blu-ray', '4K'],
    'Remux-2160p': ['4K untouched', '4K']
  };
  var GROUPS = ['SD', '720p', '1080p', '4K'];
  var FIELDS = ['min_quality', 'cutoff_quality', 'max_quality'];

  function choice(id, name, min, stop, max) {
    return { id: id, name: name, min_quality: min, cutoff_quality: stop, max_quality: max };
  }

  var PICKS = [
    choice('small', 'Small', 'DVD', 'WEBDL-720p', 'Bluray-720p'),
    choice('hd', 'Full HD', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p'),
    choice('uhd', '4K', 'WEBDL-1080p', 'Bluray-2160p', 'Bluray-2160p'),
    choice('best', 'Best', 'Bluray-1080p', 'Remux-2160p', 'Remux-2160p')
  ];

  function qualityName(name) { return (NAMES[name] || [name])[0]; }

  /* The bars of *list* (worst first): {label, group, names}. */
  function of(list) {
    var out = [];
    list.forEach(function (q) {
      var label = qualityName(q.name);
      var last = out[out.length - 1];
      if (last && last.label === label) last.names.push(q.name);
      else out.push({ label: label, group: (NAMES[q.name] || [label, '1080p'])[1], names: [q.name] });
    });
    return out;
  }

  function index(bars, name) {
    for (var i = 0; i < bars.length; i++) if (bars[i].names.indexOf(name) !== -1) return i;
    return 0;
  }

  /* The quality a bar stands for when a grip is moved onto it. */
  function nameOf(bar, lowest) {
    var web = bar.names.filter(function (n) { return n.indexOf('WEBDL-') === 0; })[0];
    return web || bar.names[lowest ? 0 : bar.names.length - 1];
  }

  /* The changes that put *rules* on the bars *at* = [lowest, good enough, highest]. */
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

  /* The changes of moving the grip of *field* to bar *i*. */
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
    var chosen = PICKS.filter(function (p) { return p.id === id; })[0];
    return place(rules, list, places(chosen, of(list)));
  }

  /* The quick choice the rules are, or null. */
  function pickOf(rules, list) {
    var bars = of(list);
    var at = places(rules, bars);
    return PICKS.filter(function (p) {
      var its = places(p, bars);
      return its[0] === at[0] && its[2] === at[2] && (!rules.upgrades_allowed || its[1] === at[1]);
    })[0] || null;
  }

  function word(rules, list) {
    var chosen = pickOf(rules, list);
    if (chosen) return chosen.name;
    var bars = of(list);
    var low = bars[index(bars, rules.min_quality)].group;
    var high = bars[index(bars, rules.max_quality)].group;
    return low === high ? low : low + ' to ' + high;
  }

  function height(i, n) { return Math.round(24 + 76 * Math.pow(i / (n - 1), 1.1)); }

  /* How bar *i* is painted: '' outside the range, 'out' for one a word refuses, 'in' below good
     enough, 'ok' from there. */
  function paint(rules, bars, at, i) {
    if (i < at[0] || i > at[2]) return '';
    if (F.effect.refusesUntouched(rules) && bars[i].names.every(F.effect.untouched)) return 'out';
    return i < at[rules.upgrades_allowed ? 1 : 0] ? 'in' : 'ok';
  }

  function mini(rules, list) {
    var bars = of(list);
    var at = places(rules, bars);
    return '<span class="stxf-mini" aria-hidden="true">' + bars.map(function (bar, i) {
      return '<i style="height:' + height(i, bars.length) + '%" class="' + paint(rules, bars, at, i) + '"></i>';
    }).join('') + '</span>';
  }

  function options(bars) {
    return GROUPS.map(function (group) {
      var inside = bars.map(function (bar, i) {
        return bar.group === group ? '<option value="' + i + '">' + F.esc(bar.label) + '</option>' : '';
      }).join('');
      return inside ? '<optgroup label="' + group + '">' + inside + '</optgroup>' : '';
    }).join('');
  }

  /* The names under the bars. A better group drawn among a worse one (a 1080p recording below a
     720p stream) sits in the worse one's stretch. */
  function zones(bars) {
    var ranks = bars.map(function (bar) { return GROUPS.indexOf(bar.group); });
    for (var i = ranks.length - 2; i >= 0; i--) ranks[i] = Math.min(ranks[i], ranks[i + 1]);
    var out = [];
    ranks.forEach(function (rank) {
      var last = out[out.length - 1];
      if (last && last.rank === rank) last.span++;
      else out.push({ rank: rank, span: 1 });
    });
    return out.map(function (z) { return '<span style="flex:' + z.span + ' 0 0">' + GROUPS[z.rank] + '</span>'; }).join('');
  }

  function end(field, side, label, inner) {
    return '<label class="stxf-end stxf-end--' + side + '"><span class="stxf-end__lbl">' + label + '</span>' +
      '<span class="stxf-end__v"><span></span>' + F.ico('i-chevron-down') + '</span>' +
      '<select aria-label="' + label + ' quality" data-end="' + field + '">' + inner + '</select></label>';
  }

  function meter(spec) {
    var list = spec.list;
    var bars = of(list);
    var n = bars.length;
    var choices = options(bars);
    var el = document.createElement('div');
    el.className = 'stxf-meter';
    el.style.setProperty('--n', n);
    el.innerHTML = '<div class="stxf-ends">' + end('min_quality', 'lo', 'Lowest', choices) + end('max_quality', 'hi', 'Highest', choices) + '</div>' +
      '<div class="stxf-track"><div class="stxf-bars" aria-hidden="true">' + bars.map(function (bar, i) {
        return '<i data-i="' + i + '" title="' + F.esc(bar.label) + '"><b style="height:' + height(i, n) + '%"></b></i>';
      }).join('') + '</div>' +
      '<span class="stxf-wash" aria-hidden="true"></span><span class="stxf-rail" aria-hidden="true"></span><span class="stxf-rail stxf-rail--b" aria-hidden="true"></span>' +
      '<span class="stxf-grip stxf-grip--lo" role="slider" tabindex="0" data-g="min_quality" aria-label="Lowest quality"></span>' +
      '<span class="stxf-grip stxf-grip--hi" role="slider" tabindex="0" data-g="max_quality" aria-label="Highest quality"></span>' +
      '<span class="stxf-flag" role="slider" tabindex="0" data-g="cutoff_quality" aria-label="Good enough at">' + F.ico('i-check') + '</span></div>' +
      '<div class="stxf-zones" aria-hidden="true">' + zones(bars) + '</div>';

    var track = el.querySelector('.stxf-track');

    function to(field, i) {
      var patch = move(spec.rules(), list, field, i);
      if (Object.keys(patch).length) spec.change(patch);
    }

    function where(field) { return index(bars, spec.rules()[field]); }

    Array.prototype.forEach.call(el.querySelectorAll('[data-g]'), function (grip) {
      var field = grip.getAttribute('data-g');
      grip.addEventListener('pointerdown', function (e) {
        if (e.button) return;
        e.preventDefault();
        grip.setPointerCapture(e.pointerId);
        grip.focus({ preventScroll: true, focusVisible: false });
        grip.classList.add('is-held');
        var box = track.getBoundingClientRect();
        var pitch = box.width / n;
        var edge = where(field) + { min_quality: 0, cutoff_quality: 0.5, max_quality: 1 }[field];
        var grab = e.clientX - box.left - edge * pitch;
        function moved(ev) {
          var x = (ev.clientX - box.left - grab) / pitch;
          to(field, field === 'min_quality' ? Math.round(x) : field === 'max_quality' ? Math.round(x) - 1 : Math.floor(x));
        }
        function up() {
          grip.classList.remove('is-held');
          grip.removeEventListener('pointermove', moved);
          grip.removeEventListener('pointerup', up);
          grip.removeEventListener('pointercancel', up);
        }
        grip.addEventListener('pointermove', moved);
        grip.addEventListener('pointerup', up);
        grip.addEventListener('pointercancel', up);
      });
      grip.addEventListener('keydown', function (e) {
        var i = where(field);
        var next = { ArrowRight: i + 1, ArrowUp: i + 1, ArrowLeft: i - 1, ArrowDown: i - 1, Home: 0, End: n - 1 }[e.key];
        if (next === undefined) return;
        e.preventDefault();
        to(field, next);
      });
    });
    el.querySelector('.stxf-bars').addEventListener('click', function (e) {
      var bar = e.target.closest('[data-i]');
      if (!bar) return;
      var rules = spec.rules();
      var x = +bar.getAttribute('data-i');
      var at = places(rules, bars);
      var nearest = Math.abs(x - at[0]) <= Math.abs(x - at[2]) ? 'min_quality' : 'max_quality';
      to(x < at[0] ? 'min_quality' : x > at[2] ? 'max_quality' : rules.upgrades_allowed ? 'cutoff_quality' : nearest, x);
    });
    Array.prototype.forEach.call(el.querySelectorAll('select'), function (select) {
      select.addEventListener('change', function () {
        to(select.getAttribute('data-end'), +select.value);
        sync();
      });
    });

    function sync() {
      var rules = spec.rules();
      var at = places(rules, bars);
      el.style.setProperty('--a', at[0]);
      el.style.setProperty('--t', at[1]);
      el.style.setProperty('--b', at[2]);
      el.classList.toggle('no-stop', !rules.upgrades_allowed);
      Array.prototype.forEach.call(el.querySelectorAll('.stxf-bars i'), function (bar, i) {
        bar.className = paint(rules, bars, at, i);
      });
      [['min_quality', 'lo', at[0]], ['max_quality', 'hi', at[2]]].forEach(function (side) {
        el.querySelector('.stxf-end--' + side[1] + ' .stxf-end__v > span').textContent = bars[side[2]].label;
        el.querySelector('select[data-end="' + side[0] + '"]').value = String(side[2]);
      });
      Array.prototype.forEach.call(el.querySelectorAll('[data-g]'), function (grip) {
        var i = at[FIELDS.indexOf(grip.getAttribute('data-g'))];
        grip.setAttribute('aria-valuemin', 0);
        grip.setAttribute('aria-valuemax', n - 1);
        grip.setAttribute('aria-valuenow', i);
        grip.setAttribute('aria-valuetext', bars[i].label);
      });
      el.querySelector('.stxf-flag').setAttribute('tabindex', rules.upgrades_allowed ? '0' : '-1');
    }

    return { el: el, sync: sync };
  }

  F.qualityName = qualityName;
  F.bars = { of: of, index: index, picks: PICKS, pick: pick, pickOf: pickOf, move: move, word: word, mini: mini, options: options };
  F.meter = meter;
})();
