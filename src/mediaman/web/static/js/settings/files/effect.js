/**
 * settings/files/effect.js — what a change of rules does to the files already there, worked out
 * from the read's stock table and rates. Pure: no page, no request. All of it is F.effect.
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var MB = 1024 * 1024;
  var GB = 1024 * MB;

  function refusesUntouched(rules) {
    return (rules.refused_terms || []).some(function (t) { return t.trim().toLowerCase() === 'remux'; });
  }

  function untouched(name) { return /^Remux-/.test(name); }

  /* What the rules take of *list*: the qualities between their bounds that no word refuses, and
     the tier a file has to reach to be good enough. Null for a bound that is not in the list. */
  function reach(rules, list) {
    var by = {};
    list.forEach(function (q) { by[q.name] = q; });
    var low = by[rules.min_quality];
    var stop = by[rules.cutoff_quality];
    var high = by[rules.max_quality];
    if (!low || !stop || !high) return null;
    var no = refusesUntouched(rules);
    return {
      by: by,
      goal: (rules.upgrades_allowed ? stop : low).tier,
      open: list.filter(function (q) { return q.tier >= low.tier && q.tier <= high.tier && !(no && untouched(q.name)); })
    };
  }

  /* The MB a minute a copy of one of *qualities* takes, within the size limits; null for none. */
  function rate(qualities, rules) {
    if (!qualities.length) return null;
    var low = Math.min.apply(null, qualities.map(function (q) { return q.mb_min[0]; }));
    var high = Math.max.apply(null, qualities.map(function (q) { return q.mb_min[1]; }));
    var min = rules.min_mb_per_min;
    var max = rules.max_mb_per_min;
    if (min !== null && min !== undefined) { low = Math.max(low, min); high = Math.max(high, min); }
    if (max !== null && max !== undefined) { low = Math.min(low, max); high = Math.min(high, max); }
    return [low, high];
  }

  /* The rate of the copy that would replace a file of *quality*, or null when it stays. */
  function better(quality, rules, taken) {
    var file = taken.by[quality];
    if (!file || file.tier >= taken.goal) return null;
    var above = taken.open.filter(function (q) { return q.tier > file.tier; });
    // The best copy on offer is taken first: what reaches the goal, up to the highest.
    var enough = above.filter(function (q) { return q.tier >= taken.goal; });
    return rate(enough.length ? enough : above, rules);
  }

  function find(list, key, id) {
    return list.filter(function (item) { return String(item[key]) === String(id); })[0] || null;
  }

  /* The rules a stock row's titles follow under *state*: their own, else their library's.
     ``state.gone`` names rules that no title has any more. */
  function rulesOf(state, row) {
    var id = String(row.own) === state.gone ? null : row.own;
    if (id === null || id === undefined) {
      var library = find(state.libraries, 'plex_library_id', row.library);
      id = library && library.profile_id;
    }
    return id === null || id === undefined ? null : find(state.profiles, 'id', id);
  }

  /* *input* is {stock, qualities, saved, draft, pick(was, now)}; *pick* says which rows count.
     ``newly`` and ``waiting`` are files that will be looked for, ``done`` ones that stop being,
     ``low`` and ``high`` the bytes more (or less) that can take, ``folders`` the most by library. */
  function work(input) {
    var out = { newly: 0, waiting: 0, done: 0, below: 0, low: 0, high: 0, libraries: {}, unknown: false, language: false };
    input.stock.forEach(function (row) {
      var was = rulesOf(input.saved, row);
      var now = rulesOf(input.draft, row);
      if (input.pick && !input.pick(was, now)) return;
      var list = input.qualities[row.kind] || [];
      var before = was && reach(was, list);
      var after = now && reach(now, list);
      if ((was && !before) || (now && !after)) { out.unknown = true; return; }
      var old = before && row.quality ? better(row.quality, was, before) : null;
      var next = after && row.quality ? better(row.quality, now, after) : null;
      var add = null;
      if (next) out.below += row.wanted;
      if (next && !old) {
        out.newly += row.wanted;
        add = [row.minutes * next[0] * MB - row.bytes, row.minutes * next[1] * MB - row.bytes];
      } else if (next && (next[0] !== old[0] || next[1] !== old[1])) {
        // Waiting before and after: what was coming is not on the disk, so only the change counts.
        var middle = (old[0] + old[1]) / 2;
        out.waiting += row.wanted;
        add = [row.minutes * (next[0] - middle) * MB, row.minutes * (next[1] - middle) * MB];
      } else if (old && !next) {
        out.done += row.wanted;
      }
      // With upgrades on, a copy in another language than the preferred one is replaced even when good enough.
      if (now && row.wanted && now.upgrades_allowed && now.preferred_language &&
          (!was || !was.upgrades_allowed || was.preferred_language !== now.preferred_language)) out.language = true;
      if (!add || !row.wanted) return;
      out.low += add[0];
      out.high += add[1];
      if (row.library !== null && row.library !== undefined) {
        out.libraries[row.library] = (out.libraries[row.library] || 0) + add[1];
      }
    });
    return out;
  }

  /* The first disk the most that may come would not fit, *here*'s folder looked at first:
     {library, free}, ``free`` null where the disk can't be told; null when all fits.
     ``rootOf(id)`` is that library's folder as the read gave it, or null. */
  function short(result, rootOf, here) {
    var disks = {};
    var order = Object.keys(result.libraries).sort(function (a) { return a === String(here) ? -1 : 1; });
    for (var i = 0; i < order.length; i++) {
      var id = order[i];
      var more = result.libraries[id];
      if (more <= 0) continue;
      var root = rootOf(id);
      if (!root || root.free_bytes === null || root.free_bytes === undefined) return { library: id, free: null };
      // Folders on one disk report the same figures.
      var disk = root.total_bytes + '/' + root.free_bytes;
      disks[disk] = (disks[disk] || 0) + more;
      if (disks[disk] > root.free_bytes) return { library: id, free: root.free_bytes };
    }
    return null;
  }

  function trim(text) { return text.replace(/\.0$/, ''); }

  function size(bytes) {
    var gb = bytes / GB;
    if (gb >= 1000) return trim((gb / 1024).toFixed(gb >= 10240 ? 0 : 1)) + ' TB';
    if (gb >= 10) return Math.round(gb) + ' GB';
    if (gb >= 1) return trim(gb.toFixed(1)) + ' GB';
    return Math.max(1, Math.round(gb * 10)) * 100 + ' MB';
  }

  /* "1 to 4 GB", "800 MB to 2 GB", "About 3 TB" without the "about". */
  function between(a, b) {
    var x = size(a);
    var y = size(b);
    if (x === y) return null;
    return (x.split(' ')[1] === y.split(' ')[1] ? x.split(' ')[0] : x) + ' to ' + y;
  }

  /* A change in room from *low* to *high* bytes. Under a gigabyte either way is no change. */
  function range(low, high) {
    if (Math.abs(low) < GB && Math.abs(high) < GB) return 'about the same room';
    if (low > -GB) {
      if (low < GB) return 'up to ' + size(high) + ' more';
      return (between(low, high) || 'about ' + size(high)) + ' more';
    }
    if (high < GB) {
      if (high > -GB) return 'up to ' + size(-low) + ' less';
      return (between(-high, -low) || 'about ' + size(-low)) + ' less';
    }
    return 'between ' + size(-low) + ' less and ' + size(high) + ' more';
  }

  function b(text) { return '<b>' + text + '</b>'; }

  /* The result in words, as HTML. *unit* is "film" or "episode"; *full* is short()'s answer with
     the disk's name in it, or null. With *gone* the rules are being deleted, so there is no "this"
     for new copies to follow. */
  function say(result, unit, full, gone) {
    if (result.unknown) return 'mediaman can’t work out what this does to the files you have.';
    var lines = [];
    if (result.newly) {
      lines.push(b('Up to ' + F.plural(result.newly, 'more ' + unit)) + ' can be replaced by better copies, a few at a time.');
      if (result.waiting) lines.push('The ' + result.waiting.toLocaleString('en-GB') + ' already waiting follow this too.');
    } else if (result.waiting) {
      lines.push(b(F.plural(result.waiting, unit)) + ' still waiting for a better copy now follow' + (result.waiting === 1 ? 's' : '') + ' this.');
    }
    if (result.newly || result.waiting) {
      var take = 'That can take ' + b(range(result.low, result.high));
      if (!full) take += '.';
      else if (full.free === null) take += '. mediaman can’t tell how much room ' + full.name + ' has.';
      else take += ', and ' + full.name + ' has <b class="stxf-warn">' + size(full.free) + '</b> left. mediaman stops when the disk runs short.';
      lines.push(take);
    }
    if (result.done) lines.push(b(F.plural(result.done, unit)) + ' now count' + (result.done === 1 ? 's' : '') + ' as good enough.');
    if (!gone && !result.newly && !result.waiting && !result.done) lines.push('New copies follow this.');
    lines.push(result.below || result.language ? 'A copy goes only when a better one is in place.' : 'Nothing you have is deleted.');
    if (result.language) lines.push('Copies in another language can also be replaced, and aren’t counted here.');
    return lines.join(' ');
  }

  /* "About 2 to 9 GB": what a copy within the rules usually takes for *minutes* of running time. */
  function copySize(rules, list, minutes) {
    var taken = reach(rules, list);
    var per = taken && rate(taken.open, rules);
    if (!per) return '';
    var low = per[0] * minutes * MB;
    var high = per[1] * minutes * MB;
    var both = between(low, high);
    return 'About ' + (both || size(high));
  }

  F.effect = {
    refusesUntouched: refusesUntouched,
    untouched: untouched,
    reach: reach,
    rate: rate,
    work: work,
    short: short,
    size: size,
    range: range,
    say: say,
    copySize: copySize
  };
})();
