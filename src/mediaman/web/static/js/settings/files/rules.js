/**
 * settings/files/rules.js — the rules of a library or of single titles: the card they are chosen
 * in, the library's page around it and the pages of named and new rules.
 *
 *   F.rules                 who uses which rules, their names and the changes a control makes
 *   F.rulesCard({pid(), library}) → {el, sync, openMore}
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var MINUTES = { movie: 120, tv: 45 };
  var CHIPS = 12;
  var SHOWN = 6;
  var MOST_WORDS = 100;
  var DEFAULTS = { movie: '1080p films', tv: '1080p TV' }; // the server's names for each kind's own
  var LANGUAGES = [['ar', 'Arabic'], ['yue', 'Cantonese'], ['zh', 'Chinese'], ['cs', 'Czech'], ['da', 'Danish'],
    ['nl', 'Dutch'], ['en', 'English'], ['fi', 'Finnish'], ['fr', 'French'], ['de', 'German'], ['el', 'Greek'],
    ['he', 'Hebrew'], ['hi', 'Hindi'], ['hu', 'Hungarian'], ['it', 'Italian'], ['ja', 'Japanese'], ['ko', 'Korean'],
    ['no', 'Norwegian'], ['pl', 'Polish'], ['pt', 'Portuguese'], ['ro', 'Romanian'], ['ru', 'Russian'],
    ['es', 'Spanish'], ['sv', 'Swedish'], ['ta', 'Tamil'], ['te', 'Telugu'], ['th', 'Thai'], ['tr', 'Turkish'],
    ['uk', 'Ukrainian']];
  var FIELDS = ['min_quality', 'cutoff_quality', 'max_quality', 'upgrades_allowed', 'upgrade_revisions',
    'dolby_vision_allowed', 'preferred_language', 'prefer_original_language', 'refuse_without_preferred',
    'refused_terms', 'min_mb_per_min', 'max_mb_per_min'];
  var FULL_HD = {
    min_quality: 'HDTV-720p', cutoff_quality: 'Bluray-1080p', max_quality: 'Bluray-1080p',
    upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true,
    preferred_language: null, prefer_original_language: false, refuse_without_preferred: false,
    refused_terms: [], min_mb_per_min: null, max_mb_per_min: null
  };

  /* Rules asked to be deleted, while their toast still offers Undo. */
  var deleted = {};

  function isNew(id) { return /^new-/.test(String(id)); }

  function fieldsOf(profile) {
    var out = {};
    FIELDS.forEach(function (key) { out[key] = JSON.parse(JSON.stringify(profile[key])); });
    return out;
  }

  /* The libraries that use rules *pid* in the draft. */
  function users(pid) {
    return F.draft.libraries.filter(function (l) { return String(l.profile_id) === String(pid); })
      .map(function (l) { return String(l.plex_library_id); });
  }

  /* The library these rules are called after, or null for rules with a name of their own: those
     made for single titles, and those no library uses. Where several share them, the one they were
     named after, else the first. */
  function owner(profile) {
    if (profile.for_titles) return null;
    var held = users(profile.id);
    var name = String(profile.name || '').trim();
    return held.filter(function (id) {
      var its = F.libraryName(id);
      return name === its || name.replace(/ \d+$/, '') === its;
    })[0] || held[0] || null;
  }

  /* New rules nobody has touched: they are not saved, and not listed. */
  function blank(profile) {
    return isNew(profile.id) && !profile.for_library && !String(profile.name || '').trim() &&
      !users(profile.id).length && JSON.stringify(fieldsOf(profile)) === profile._blank;
  }

  /* Listed with the rules for single titles: made for them, given to one, or nobody's. A library's
     rules are reached from its own page; those it has just left are listed once a save has kept them. */
  function named(profile) {
    if (deleted[profile.id] || blank(profile)) return false;
    if (profile.for_titles || profile.titles.length) return true;
    if (users(profile.id).length || profile.for_library || profile.name === DEFAULTS[profile.kind]) return false;
    return !F.saved.libraries.some(function (l) { return String(l.profile_id) === String(profile.id); });
  }

  function label(profile) {
    var of = owner(profile);
    if (of !== null) return F.libraryName(of);
    return String(profile.name || '').trim() || (profile.for_library ? F.libraryName(profile.for_library) : 'New rules');
  }

  /* The rules a library with none yet starts from: its kind's default ones, as the server picks. */
  function starting(kind) {
    var found = F.data.profiles.filter(function (p) { return p.kind === kind && p.name === DEFAULTS[kind]; })[0];
    return fieldsOf(found || FULL_HD);
  }

  function shownGb(mb, kind) {
    if (mb === null || mb === undefined) return '';
    var gb = mb * MINUTES[kind] / 1024;
    return String(Math.round(gb * (gb < 1 ? 100 : 10)) / (gb < 1 ? 100 : 10));
  }

  /* MB a minute of what is typed in GB, null for nothing typed (any size) and undefined for what
     is no size; the stored value where the text still says it. */
  function typedMb(text, kind, stored) {
    var clean = text.trim().replace(/\s*gb$/i, '').replace(',', '.');
    if (!clean) return null;
    var gb = /^(\d+\.?\d*|\.\d+)$/.test(clean) ? parseFloat(clean) : 0;
    if (!(gb > 0)) return undefined;
    return clean === shownGb(stored, kind) ? stored : gb * 1024 / MINUTES[kind];
  }

  function language(profile) {
    return profile.preferred_language || (profile.prefer_original_language ? 'orig' : '');
  }

  /* The changes of choosing *value* in the language list. */
  function languagePatch(value) {
    var patch = { preferred_language: value && value !== 'orig' ? value : null, prefer_original_language: value === 'orig' };
    if (!value) patch.refuse_without_preferred = false;
    return patch;
  }

  function without(terms) {
    return terms.filter(function (t) { return t.trim().toLowerCase() !== 'remux'; });
  }

  /* The library whose page last changed each rules, by their id. */
  var edited = {};

  /* Changes rules *pid* from the page of *libraryId*, or from their own (null). */
  function edit(pid, patch, libraryId) {
    var profile = F.profile(pid);
    if (!profile) return false;
    Object.assign(profile, patch);
    edited[profile.id] = libraryId;
    return true;
  }

  /* Others than the library follow these rules too. */
  function shared(profile, libraryId) {
    return profile.for_titles || profile.titles.length || users(profile.id).some(function (id) { return id !== libraryId; });
  }

  /* Gives the library the rules *id*. What its page changed in rules that others follow goes with
     it at most, never to them: those rules are put back. */
  function use(libraryId, id) {
    var entry = F.library(libraryId);
    var left = F.profile(entry.profile_id);
    var stored = left && savedIn(F.saved.profiles, 'id', left.id);
    if (stored && String(left.id) !== String(id) && edited[left.id] === libraryId && shared(left, libraryId)) {
      Object.assign(left, fieldsOf(stored));
    }
    entry.profile_id = id;
  }

  /* The library's saved rules where only it used them, else a copy of the ones it has now. */
  function useOwn(libraryId) {
    var now = F.profile(F.library(libraryId).profile_id);
    var stored = savedIn(F.saved.libraries, 'plex_library_id', libraryId);
    var was = stored && F.profile(stored.profile_id);
    use(libraryId, was && !shared(was, libraryId) ? was.id
      : F.addProfile(Object.assign(fieldsOf(now), { kind: now.kind, for_library: libraryId })));
  }

  /* What Save must not send. */
  F.checks.push(function () {
    var seen = {};
    var all = F.draft.profiles.filter(function (p) {
      return !deleted[p.id] && !blank(p) && !(isNew(p.id) && p.for_library && !users(p.id).length);
    });
    for (var i = 0; i < all.length; i++) {
      var p = all[i];
      var name = String(p.name || '').trim();
      var at = { profile: String(p.id) };
      if (!name && !(isNew(p.id) && p.for_library)) return { message: 'Give the rules a name.', at: at };
      if (name && seen[name]) return { message: 'There are already rules called “' + name + '”.', at: at };
      if (name) seen[name] = true;
      if (p.min_mb_per_min !== null && p.max_mb_per_min !== null && p.min_mb_per_min > p.max_mb_per_min) {
        return { message: 'The smallest file is bigger than the largest.', at: at };
      }
    }
    return null;
  });

  /* ── The card ── */

  function rootOf(id) {
    var entry = F.library(id);
    var rootId = entry && entry.root_folder_id;
    return F.data.roots.filter(function (r) { return r.id === rootId; })[0] || null;
  }

  function savedIn(list, key, id) {
    return list.filter(function (x) { return String(x[key]) === String(id); })[0] || null;
  }

  function sizeRow(side, title, sub, rule) {
    return F.row(title, sub, '<span class="thresh-field"><input class="inp inp--num" inputmode="decimal" autocomplete="off" data-size="' + side +
      '" aria-label="' + title + ', GB" placeholder="Any"><span class="unit">GB</span></span>', rule);
  }

  function note(attr, button, words) {
    return '<p class="stxf-warn" ' + attr + '><span></span> <button type="button" class="setg-retry" ' + button + '>' + words + '</button></p>';
  }

  function rulesCard(spec) {
    var libraryId = spec.library === undefined ? null : spec.library;
    var kind = F.profile(spec.pid()).kind;
    var list = F.data.qualities[kind];
    var unit = kind === 'movie' ? 'film' : 'episode';
    var el = document.createElement('div');
    el.className = 'setg-card stxf-rules';
    var meter = F.meter({ list: list, rules: rules, change: change });
    var stops = F.bars.options(F.bars.of(list));

    el.innerHTML = '<div class="setg-card-bd">' +
      (libraryId === null ? '' : F.foldHtml('<div class="stxf-share"><p data-who></p><button type="button" class="btn-test" data-own>Use its own</button></div>', false, 'data-shared')) +
      '<div class="stxf-range" data-rule="lo hi">' + F.seg('pick', F.bars.picks.map(function (p) { return [p.id, p.name]; }), '', 'How good') +
        '<div data-meter></div><p class="stxf-cap" data-cap></p></div>' +
      F.row('Keep looking for better', '<span data-upnote></span>', F.tog('upgrades_allowed', true, 'Keep looking for better copies')) +
      F.foldHtml(F.row('Good enough at', '', '<select class="inp" aria-label="Good enough at" data-stop>' + stops + '</select>'), false, 'data-stopf') +
      F.foldHtml('<div class="stxf-fxw"><div class="stxf-fx"><p data-fx></p>' + note('data-tight', 'data-lift', 'Remove the limit') +
        note('data-untouched', 'data-allow', 'Allow them') + '</div></div>', false, 'data-fxf role="status"') +
      F.row('Dolby Vision', 'Turn it off if ' + (kind === 'movie' ? 'films' : 'shows') + ' look green or purple on your TV.',
        F.tog('dolby_vision_allowed', true, 'Dolby Vision'), 'data-rule="dv"') +
      F.row('Language', '<span data-langnote></span>', '<select class="inp" aria-label="Language" data-lang><option value="">Any</option>' +
        '<option value="orig">The original</option><optgroup label="Always">' + LANGUAGES.map(function (l) {
          return '<option value="' + l[0] + '">' + l[1] + '</option>';
        }).join('') + '</optgroup></select>', 'data-rule="language"') +
      F.foldHtml(F.row('<span data-onlylbl></span>', 'Other languages are refused, even if nothing else turns up.',
        F.tog('refuse_without_preferred', false, 'Only this language')), false, 'data-onlyf') +
      '<button type="button" class="stxf-more" aria-expanded="false" data-more><span>More rules<small data-moresub></small></span>' + F.ico('i-chevron-down') + '</button>' +
      F.foldHtml('<div class="setg-row stxf-words" data-rule="terms"><div><div class="setg-row-lbl">Refused words</div>' +
          '<div class="setg-row-sub">A copy with one of these in its name is never taken.</div></div>' +
          '<div class="stxf-chips"><ul data-chips aria-label="Refused words"></ul><form data-add novalidate>' +
          '<input class="inp" type="text" maxlength="100" aria-label="Add a word" placeholder="Add a word" enterkeyhint="done" autocapitalize="off" autocomplete="off" spellcheck="false">' +
          '<button type="submit" class="btn btn--secondary btn--icon" aria-label="Add">' + F.ico('i-plus') + '</button></form></div></div>' +
        sizeRow('max_mb_per_min', 'Largest file', kind === 'movie' ? 'For a two-hour film.' : 'For a 45-minute episode.', 'data-rule="big small"') +
        sizeRow('min_mb_per_min', 'Smallest file', 'Very small ones are often bad copies.') +
        '<p class="stxf-err" data-sizeerr role="alert" hidden></p>' +
        F.row('Swap in repaired copies', 'When the people who made a faulty copy put out a fixed one.',
          F.tog('upgrade_revisions', true, 'Swap in repaired copies')) +
        (libraryId === null ? '' : F.foldHtml(F.row('Use the rules of', 'They change together.',
          '<select class="inp" aria-label="Use the rules of" data-same></select>'), false, 'data-samef')),
        false, 'data-moref') +
      '</div>';

    function q(name) { return el.querySelector('[data-' + name + ']'); }
    function each(selector, fn) { Array.prototype.forEach.call(el.querySelectorAll(selector), fn); }
    function rules() { return F.profile(spec.pid()); }

    function change(patch) {
      if (!edit(spec.pid(), patch, libraryId)) return;
      sync();
      F.changed();
    }

    q('meter').replaceWith(meter.el);
    var chips = q('chips');
    var allChips = false;
    var drawn = null;
    var first = true;
    var notSize = ''; // said once something typed as a size was none

    function drawChips(added) {
      var terms = rules().refused_terms;
      var text = JSON.stringify(terms) + allChips;
      if (text === drawn) return;
      drawn = text;
      var listed = allChips || terms.length <= CHIPS + 1 ? terms : terms.slice(0, CHIPS);
      chips.innerHTML = listed.map(function (t) {
        return '<li class="stxf-chip' + (t === added ? ' is-new' : '') + '"><span title="' + F.esc(t) + '">' + F.esc(t) +
          '</span><button type="button" aria-label="Remove ' + F.esc(t) + '" data-term="' + F.esc(t) + '">' + F.ico('i-xmark') + '</button></li>';
      }).join('') + (listed.length < terms.length
        ? '<li><button type="button" class="stxf-chip stxf-chip--all">Show all ' + terms.length + '</button></li>' : '');
      chips.hidden = !terms.length;
    }

    var addForm = q('add');
    var addInput = addForm.querySelector('input');
    chips.addEventListener('click', function (e) {
      if (e.target.closest('.stxf-chip--all')) { allChips = true; drawChips(); return; }
      var b = e.target.closest('[data-term]');
      if (!b) return;
      change({ refused_terms: rules().refused_terms.filter(function (t) { return t !== b.getAttribute('data-term'); }) });
      addInput.focus({ preventScroll: true });
    });
    addForm.addEventListener('submit', function (e) {
      e.preventDefault();
      var word = addInput.value.trim();
      var terms = rules().refused_terms;
      if (!word) return;
      addInput.value = '';
      if (terms.length >= MOST_WORDS || terms.some(function (t) { return t.toLowerCase() === word.toLowerCase(); })) return;
      allChips = allChips || terms.length > CHIPS;
      rules().refused_terms = terms.concat(word);
      drawChips(word);
      change({});
    });

    var picks = el.querySelector('[data-seg="pick"]');
    F.wireSeg(picks, function (id) { change(F.bars.pick(rules(), list, id)); });
    each('[data-tog]', function (tog) {
      F.wireTog(tog, function (on) {
        var patch = {};
        patch[tog.getAttribute('data-tog')] = on;
        change(patch);
      });
    });
    q('stop').addEventListener('change', function () { change(F.bars.move(rules(), list, 'cutoff_quality', +q('stop').value)); sync(); });
    q('lang').addEventListener('change', function () { change(languagePatch(q('lang').value)); });
    each('[data-size]', function (input) {
      var field = input.getAttribute('data-size');
      var was = rules()[field]; // the limit as the typing began
      var none = (field === 'max_mb_per_min' ? 'Largest' : 'Smallest') +
        ' file: that isn’t a size, so it stays as it was. Type a number of GB, or leave it empty for any.';
      input.addEventListener('focus', function () { was = rules()[field]; });
      input.addEventListener('input', function () {
        var saved = savedIn(F.saved.profiles, 'id', spec.pid());
        var mb = typedMb(input.value, kind, saved ? saved[field] : null);
        // "0" and "0." may yet become a size: they are only called none when the field is left.
        notSize = mb === undefined && !/^\s*0*[.,]?0*\s*$/.test(input.value) ? none : '';
        var patch = {};
        patch[field] = mb === undefined ? was : mb;
        change(patch);
      });
      input.addEventListener('blur', function () {
        if (typedMb(input.value, kind, null) === undefined) notSize = none;
        sync();
      });
    });
    q('lift').addEventListener('click', function () { change({ max_mb_per_min: null }); });
    q('allow').addEventListener('click', function () { change({ refused_terms: without(rules().refused_terms) }); });
    var more = q('more');
    function openMore(open, now) {
      more.setAttribute('aria-expanded', String(open));
      F.fold(q('moref'), open, now);
    }
    more.addEventListener('click', function () { openMore(more.getAttribute('aria-expanded') !== 'true'); });

    function choose(id) {
      if (id === undefined) useOwn(libraryId);
      else use(libraryId, id);
      sync();
      F.changed();
    }

    if (libraryId !== null) {
      q('own').addEventListener('click', function () { choose(); });
      q('same').addEventListener('change', function () {
        var value = q('same').value;
        choose(value === 'own' ? undefined : F.profile(value).id);
      });
    }

    function caption(profile) {
      var size = F.effect.copySize(profile, list, MINUTES[kind]);
      var out = size ? size + (kind === 'movie' ? ' a film.' : ' an episode.') : 'No quality in this range can be taken.';
      if (libraryId === null) return out;
      var mine = F.data.stock.filter(function (row) {
        return String(row.library) === libraryId && row.own === null && row.kind === kind;
      });
      var total = mine.reduce(function (n, row) { return n + row.wanted; }, 0);
      if (!total) return out;
      var good = total - F.effect.work({ stock: mine, qualities: F.data.qualities, saved: F.draft, draft: F.draft }).below;
      if (good === total) return out + ' All your ' + unit + 's are good enough.';
      return out + ' <b>' + good.toLocaleString('en-GB') + '</b> of your ' + F.plural(total, unit) + (good === 1 ? ' is' : ' are') + ' good enough.';
    }

    /* The rules the view had at the last save. */
    function before(profile) {
      var saved = libraryId === null ? null : savedIn(F.saved.libraries, 'plex_library_id', libraryId);
      return savedIn(F.saved.profiles, 'id', libraryId === null ? profile.id : saved && saved.profile_id);
    }

    function reached(profile) {
      return JSON.stringify([profile.min_quality, profile.cutoff_quality, profile.max_quality, profile.upgrades_allowed,
        F.effect.refusesUntouched(profile), profile.min_mb_per_min, profile.max_mb_per_min]);
    }

    /* What saving would do to the files already there, or ''. */
    function effect(profile) {
      var pid = String(profile.id);
      var result = F.effect.work({
        stock: F.data.stock, qualities: F.data.qualities, saved: F.saved, draft: F.draft,
        pick: function (was, now) { return !!(was && String(was.id) === pid) || !!(now && String(now.id) === pid); }
      });
      var was = before(profile);
      var moved = was && reached(was) !== reached(profile);
      if (!moved && !result.unknown && !result.newly && !result.waiting && !result.done && !result.language) return '';
      var short = F.effect.short(result, rootOf, libraryId);
      if (short) {
        short.name = short.library === libraryId ? 'the disk' : 'the disk for ' + F.esc(F.libraryName(short.library));
      }
      return F.effect.say(result, unit, short);
    }

    /* The size limit keeps out the highest quality the words still let through. */
    function tightLimit(profile) {
      var taken = F.effect.reach(profile, list);
      var top = taken && taken.open[taken.open.length - 1];
      if (profile.max_mb_per_min === null || !top || profile.max_mb_per_min >= top.mb_min[0]) return '';
      return 'Files over ' + shownGb(profile.max_mb_per_min, kind) + ' GB for ' + (kind === 'movie' ? 'two hours' : 'a 45-minute episode') +
        ' are refused, so ' + F.qualityName(top.name) + ' won’t come.';
    }

    function untouchedNote(profile) {
      var bars = F.bars.of(list);
      var low = F.bars.index(bars, profile.min_quality);
      var high = F.bars.index(bars, profile.max_quality);
      var inside = bars.slice(low, high + 1).some(function (bar) { return bar.names.every(F.effect.untouched); });
      if (!F.effect.refusesUntouched(profile) || !inside) return '';
      var lost = F.effect.untouched(profile.max_quality) ? profile.max_quality
        : profile.upgrades_allowed && F.effect.untouched(profile.cutoff_quality) ? profile.cutoff_quality : '';
      return 'Untouched copies are refused: “remux” is a refused word' + (lost ? ', so ' + F.qualityName(lost) + ' won’t come.' : '.');
    }

    function say(name, words) {
      var p = q(name);
      p.hidden = !words;
      p.querySelector('span').textContent = words;
    }

    function syncShared(profile) {
      var others = users(profile.id).filter(function (id) { return id !== libraryId; }).map(F.libraryName);
      if (profile.titles.length) others.push(F.plural(profile.titles.length, 'title'));
      var shared = others.length || profile.for_titles;
      var of = owner(profile);
      if (shared) {
        var withThem = F.esc(F.join(others)) + '. A change here changes them too.';
        // A library's rules have no name to lead with: the page is already called by it.
        q('who').innerHTML = of !== null ? 'Shared with ' + withThem
          : '<b>' + F.esc(label(profile)) + '</b>' + (others.length ? ', shared with ' + withThem : ', the rules you made for single titles.');
      }
      F.fold(q('shared'), !!shared, first);

      // A library's own are offered under its name, this one's as the first choice.
      var mine = of === libraryId;
      var choices = F.draft.profiles.filter(function (p) {
        if (p.kind !== kind || p === profile && mine) return false;
        var theirs = owner(p);
        return theirs !== libraryId && (theirs !== null || named(p));
      });
      var select = q('same');
      select.innerHTML = '<option value="own">' + F.esc(F.libraryName(libraryId)) + '</option>' + choices.map(function (p) {
        return '<option value="' + F.esc(p.id) + '">' + F.esc(label(p)) + '</option>';
      }).join('');
      select.value = mine ? 'own' : String(profile.id);
      F.fold(q('samef'), !!choices.length, first);
    }

    function sync() {
      var profile = rules();
      if (!profile) return;
      meter.sync();
      var chosen = F.bars.pickOf(profile, list);
      F.setSeg(picks, chosen ? chosen.id : '');
      q('cap').innerHTML = caption(profile);
      q('upnote').textContent = profile.upgrades_allowed ? 'Better copies replace what you have.'
        : 'The first good copy stays. One below the lowest is still replaced' + (profile.upgrade_revisions ? ', and a repaired copy swaps in.' : '.');
      each('[data-tog]', function (tog) { F.setTog(tog, profile[tog.getAttribute('data-tog')]); });

      var bars = F.bars.of(list);
      var stop = q('stop');
      var low = F.bars.index(bars, profile.min_quality);
      var high = F.bars.index(bars, profile.max_quality);
      Array.prototype.forEach.call(stop.querySelectorAll('option'), function (o) { o.disabled = +o.value < low || +o.value > high; });
      stop.value = String(F.bars.index(bars, profile.cutoff_quality));
      F.fold(q('stopf'), profile.upgrades_allowed, first);

      var typing = document.activeElement && el.contains(document.activeElement) && document.activeElement.hasAttribute('data-size');
      var tight = tightLimit(profile);
      // The box keeps its height while a size is typed; the field says it meanwhile.
      if (!typing) {
        var words = effect(profile);
        var skipped = untouchedNote(profile);
        if (words || tight || skipped) {
          q('fx').innerHTML = words;
          q('fx').hidden = !words;
          say('tight', tight);
          say('untouched', skipped);
        }
        F.fold(q('fxf'), !!(words || tight || skipped), first);
      }

      var lang = language(profile);
      var select = q('lang');
      if (lang && !select.querySelector('option[value="' + lang + '"]')) {
        var extra = document.createElement('option');
        extra.value = lang;
        extra.textContent = lang;
        select.appendChild(extra);
      }
      select.value = lang;
      q('langnote').textContent = profile.preferred_language
        ? 'Comes before picture quality, and a copy in it is never swapped for another language.'
        : 'Takes copies in the original language, or naming none.';
      if (lang) {
        var name = (LANGUAGES.filter(function (l) { return l[0] === lang; })[0] || [lang, lang])[1];
        q('onlylbl').textContent = lang === 'orig' ? 'Only the original language' : 'Only ' + name;
      }
      F.fold(q('onlyf'), !!lang, first);

      drawChips();
      each('[data-size]', function (input) {
        if (document.activeElement !== input) input.value = shownGb(profile[input.getAttribute('data-size')], kind);
      });
      var min = profile.min_mb_per_min;
      var max = profile.max_mb_per_min;
      var bad = min !== null && max !== null && min > max;
      var wrong = bad ? 'The smallest is bigger than the largest.' : notSize || (typing ? tight : '');
      q('sizeerr').hidden = !wrong;
      q('sizeerr').textContent = wrong;
      each('[data-size]', function (input) { input.setAttribute('aria-invalid', String(bad)); });
      var count = profile.refused_terms.length;
      q('moresub').textContent = [count ? F.plural(count, 'refused word') : '',
        max !== null ? 'up to ' + shownGb(max, kind) + ' GB' : '',
        min !== null ? 'at least ' + shownGb(min, kind) + ' GB' : '',
        profile.upgrade_revisions ? '' : 'repaired copies ignored'].filter(Boolean).join(', ') || 'Refused words, file sizes';

      if (libraryId !== null) syncShared(profile);
      first = false;
    }

    sync();
    return { el: el, sync: sync, openMore: openMore };
  }

  /* Shows the rule that was asked for by name (lo, hi, dv, terms, language, small, big). */
  function flash(v) {
    var rule = v.state.rule;
    if (!rule) return;
    if (rule === 'terms' || rule === 'big' || rule === 'small') v.card.openMore(true, true);
    var target = v.body.querySelector('[data-rule~="' + rule + '"]');
    if (!target) return;
    var box = target.getBoundingClientRect();
    var view = v.el.getBoundingClientRect();
    v.el.scrollTop += box.top - view.top - Math.max(24, (view.height - box.height) / 2);
    target.classList.add('stxf-flashed');
    setTimeout(function () { target.classList.remove('stxf-flashed'); }, 1900);
  }

  /* ── A library's page ── */

  function saved(id) { return savedIn(F.saved.libraries, 'plex_library_id', id); }

  function drawWhere(v) {
    var id = v.arg;
    var entry = F.library(id);
    var shows = entry.kind !== 'movie';
    var box = v.body.querySelector('[data-where]');
    var rest = box.querySelector('[data-rest]');
    var was = saved(id);
    var out = '';
    var twins = F.draft.libraries.filter(function (l) { return l.kind === entry.kind; }).length > 1;
    if (twins && was && was.kind === entry.kind) {
      var taker = F.data.libraries.filter(function (l) { return l.kind === entry.kind && l.takes_requests; })[0];
      if (taker) {
        out += F.row('New requests', String(taker.plex_library_id) === id ? 'Come to this library.'
          : 'Go to ' + F.esc(F.libraryName(taker.plex_library_id)) + '.', '');
      }
    }
    var fetched = 'For what is brought in from Plex. What people ask for is always fetched.';
    if (shows) {
      out += F.row('Kind', 'Decides how episodes count.', F.seg('kind', [['tv', 'TV'], ['anime', 'Anime']], entry.kind, 'Kind'));
      out += F.row('Episodes to get', fetched, '<select class="inp" aria-label="Episodes to get" data-get>' +
        '<option value="all">Every one</option><option value="future">Only new ones</option><option value="none">None</option></select>');
    } else {
      out += F.row('Get films when they are added', fetched, F.tog('get', follows(entry, false) !== 'none', 'Get films when they are added'));
    }
    if (out !== v.where) {
      v.where = out;
      rest.innerHTML = out;
      if (shows) {
        F.wireSeg(rest.querySelector('[data-seg="kind"]'), function (kind) {
          var now = F.library(id);
          now.kind = kind;
          now.series_type_default = was && was.kind === kind ? was.series_type_default : kind === 'anime' ? 'anime' : 'standard';
          F.changed();
          drawWhere(v);
          rest.querySelector('[data-seg="kind"] [aria-checked="true"]').focus({ preventScroll: true });
        });
        rest.querySelector('[data-get]').addEventListener('change', function (e) {
          F.library(id).monitor_new = e.target.value;
          F.changed();
        });
      } else {
        F.wireTog(rest.querySelector('[data-tog="get"]'), function (on) {
          F.library(id).monitor_new = on ? 'all' : 'none';
          F.changed();
        });
      }
    }
    if (shows) {
      F.setSeg(rest.querySelector('[data-seg="kind"]'), entry.kind);
      rest.querySelector('[data-get]').value = follows(entry, true);
    } else {
      F.setTog(rest.querySelector('[data-tog="get"]'), follows(entry, false) !== 'none');
    }
    var has = was && F.data.stock.some(function (row) { return String(row.library) === id && row.files; });
    v.body.querySelector('[data-stay]').textContent = !has ? ''
      : shows ? 'Shows you already have stay where they are, and keep how they count.' : 'Films you already have stay where they are.';
  }

  F.register('library', {
    title: function (v) { return F.libraryName(v.arg); },
    exists: function (v) { return F.libs.has(v.arg); },
    draw: function (v) {
      var id = v.arg;
      // Set up only while this page is on show, unless something on it is changed.
      var made = F.libs.setUp(id);
      var entry = F.library(id);
      v.mark = made ? JSON.stringify([entry, F.profile(entry.profile_id)]) : null;
      var bare = !entry.root_folder_id && !entry.new_folder;
      var shows = entry.kind !== 'movie';
      var where = '<h3 class="yo-group__head' + (bare ? ' stxf-h1' : '') + '">' + (shows ? 'New shows' : 'New films') + '</h3>' +
        '<div class="setg-card"><div class="setg-card-bd" data-where><div data-folder></div><div data-rest></div></div></div>' +
        '<p class="stxf-foot" data-stay></p>';
      v.body.innerHTML = F.head(v) + (bare ? where + '<h3 class="yo-group__head">Quality</h3><div data-rules></div>'
        : '<div data-rules></div>' + where);
      v.card = rulesCard({ pid: function () { var e = F.library(id); return e && e.profile_id; }, library: id });
      v.body.querySelector('[data-rules]').replaceWith(v.card.el);
      v.folder = F.folderBlock(id, bare);
      v.body.querySelector('[data-folder]').replaceWith(v.folder.el);
      v.body.querySelector('.setg-block-hd').after(v.folder.ask);
      v.where = null;
      drawWhere(v);
      if (made) F.changed();
    },
    redraw: function (v, why) {
      // Discarded, or gone at a read: a library that was never saved has nothing to show.
      var entry = F.library(v.arg);
      if (!entry || !F.profile(entry.profile_id) || (why === 'discard' && !saved(v.arg))) {
        setTimeout(F.up, 0);
        return;
      }
      if (why === 'saved') v.mark = null;
      v.card.sync();
      v.folder.sync();
      drawWhere(v);
    },
    shown: flash,
    refused: function (v, at, message) {
      if (at.library !== undefined && String(at.library) === v.arg) v.folder.refused(message);
    },
    gone: function (v) {
      var entry = F.draft && F.library(v.arg);
      if (!v.mark || !entry || JSON.stringify([entry, F.profile(entry.profile_id)]) !== v.mark) return;
      F.libs.drop(v.arg);
      F.changed();
    }
  });

  /* ── Named rules ── */

  /* What deleting saved rules does to the files on them, in words, as a save's change is said: each
     library using them gets Full HD rules of its own, and their titles follow their library's. */
  function cost(profile) {
    var pid = String(profile.id);
    var fullHd = Object.assign(fieldsOf(FULL_HD), { id: 'full-hd' });
    var result = F.effect.work({
      stock: F.data.stock, qualities: F.data.qualities, saved: F.saved,
      draft: {
        gone: pid,
        profiles: F.saved.profiles.concat(fullHd),
        libraries: F.saved.libraries.map(function (l) {
          return String(l.profile_id) === pid ? Object.assign({}, l, { profile_id: fullHd.id }) : l;
        })
      },
      pick: function (was) { return !!was && String(was.id) === pid; }
    });
    var short = F.effect.short(result, rootOf, null);
    if (short) short.name = 'the disk for ' + F.libraryName(short.library);
    return F.effect.say(result, profile.kind === 'movie' ? 'film' : 'episode', short, true).replace(/<[^>]+>/g, '');
  }

  /* Takes out of the draft what was changed about rules that are to be deleted, so that no save
     sends it; the function returned puts it back. */
  function setAside(pid) {
    var stored = savedIn(F.saved.profiles, 'id', pid);
    var profile = F.profile(pid);
    var edits = {};
    FIELDS.concat('name').forEach(function (key) {
      if (JSON.stringify(profile[key]) !== JSON.stringify(stored[key])) edits[key] = profile[key];
    });
    Object.assign(profile, JSON.parse(JSON.stringify(stored)));
    var moved = F.draft.libraries.filter(function (l) {
      var was = saved(l.plex_library_id);
      return String(l.profile_id) === String(pid) && !(was && String(was.profile_id) === String(pid));
    }).map(function (l) {
      var was = saved(l.plex_library_id);
      var kind = F.libs.rulesKind(l.kind);
      l.profile_id = was ? was.profile_id
        : F.addProfile(Object.assign(starting(kind), { kind: kind, for_library: String(l.plex_library_id) }));
      return { id: String(l.plex_library_id), to: l.profile_id };
    });
    return function () {
      if (F.profile(pid)) Object.assign(F.profile(pid), edits);
      moved.forEach(function (m) {
        var entry = F.library(m.id);
        if (entry && entry.profile_id === m.to) entry.profile_id = pid;
      });
    };
  }

  function removeRules(profile) {
    var pid = profile.id;
    var name = label(profile);
    var libraries = F.saved.libraries.filter(function (l) { return String(l.profile_id) === String(pid); })
      .map(function (l) { return F.libraryName(l.plex_library_id); });
    var titles = profile.titles.length;
    var body = libraries.length || titles
      ? (libraries.length ? F.join(libraries) + (libraries.length > 1 ? ' get' : ' gets') + ' Full HD rules. ' : '') +
        (titles ? F.plural(titles, 'title') + (titles > 1 ? ' follow their library. ' : ' follows its library. ') : '') + cost(profile)
      : 'Nothing uses them.';
    window.UIFeedback.confirm({
      title: 'Delete “' + (name.length > 60 ? name.slice(0, 57) + '…' : name) + '”?',
      body: body, confirmLabel: 'Delete', confirmVariant: 'danger'
    }).then(function (yes) {
      if (!yes) return;
      deleted[pid] = true;
      var back = setAside(pid);
      F.changed();
      F.up();
      function keep() {
        delete deleted[pid];
        back();
        F.changed();
        F.home.paint();
      }
      function gone() { F.reload().then(function () { delete deleted[pid]; }); }
      F.later('Rules deleted', { method: 'DELETE', url: '/api/engine/profiles/' + pid + '?let_go=1' }, keep).then(function (answer) {
        if (answer) gone();
      }, function (err) {
        // Deleted by someone else meanwhile.
        if (err && err.status === 404) { gone(); return; }
        keep();
        var held = err && err.data && err.data.titles;
        window.UIFeedback.error(MM.api.messageOf(err, 'The rules couldn’t be deleted.') +
          (held ? ' ' + held.slice(0, 3).join(', ') + (held.length > 3 ? '…' : '') : ''));
      });
    });
  }

  function drawUsed(v) {
    var profile = F.profile(v.pid);
    var box = v.body.querySelector('[data-used]');
    if (isNew(v.pid)) { box.innerHTML = ''; return; }
    var libraries = users(profile.id);
    var titles = profile.titles;
    var listed = v.allTitles || titles.length <= SHOWN ? titles : titles.slice(0, SHOWN - 1);
    var out = '<h3 class="yo-group__head">Used by</h3><div class="setg-card"><div class="setg-card-bd">' +
      (libraries.length || titles.length
        ? '<ul class="stxf-used">' + libraries.map(function (id) {
          return '<li>' + F.esc(F.libraryName(id)) + '<small>Library</small></li>';
        }).join('') + listed.map(function (t) { return '<li>' + F.esc(t.name) + '</li>'; }).join('') + '</ul>' +
          (listed.length < titles.length ? '<button type="button" class="stxf-more" data-all><span>Show all ' + titles.length + '</span>' + F.ico('i-chevron-down') + '</button>' : '')
        : '<div class="tv-empty">Nothing yet. Pick these rules on a title’s own page.</div>') +
      '</div></div><button type="button" class="btn yo-wide-btn" data-kill>Delete these rules</button>';
    if (out === v.used) return;
    v.used = out;
    box.innerHTML = out;
    var all = box.querySelector('[data-all]');
    if (all) all.addEventListener('click', function () { v.allTitles = true; drawUsed(v); });
    box.querySelector('[data-kill]').addEventListener('click', function () { removeRules(F.profile(v.pid)); });
  }

  function addBlank(kind, name) {
    var fields = fieldsOf(FULL_HD);
    return F.addProfile(Object.assign(fields, {
      kind: kind, name: name, for_titles: true, _blank: JSON.stringify(fieldsOf(FULL_HD))
    }));
  }

  function drawCard(v) {
    v.card = rulesCard({ pid: function () { return v.pid; } });
    var box = v.body.querySelector('[data-rules]');
    box.textContent = '';
    box.appendChild(v.card.el);
  }

  function drawRules(v) {
    var profile = F.profile(v.pid);
    var choose = isNew(v.pid) && !users(v.pid).length;
    var head = owner(profile) === null
      ? '<div class="setg-card"><div class="setg-card-bd">' +
        F.row('Name', '', '<input class="inp inp--fluid" type="text" maxlength="100" aria-label="Name" placeholder="Such as Small files" autocomplete="off" data-name>') +
        (choose ? F.row('For', '', F.seg('for', [['movie', 'Films'], ['tv', 'Shows']], profile.kind, 'For')) : '') +
        '</div></div>'
      : '';
    v.used = null;
    v.body.innerHTML = F.head(v) + head + '<div data-rules></div><div data-used></div>';
    var input = v.body.querySelector('[data-name]');
    if (input) {
      input.value = profile.name || '';
      input.addEventListener('input', function () {
        F.profile(v.pid).name = input.value;
        input.removeAttribute('aria-invalid');
        F.changed();
      });
    }
    if (choose) {
      F.wireSeg(v.body.querySelector('[data-seg="for"]'), function (kind) {
        var name = F.profile(v.pid).name;
        drop(v.pid);
        v.pid = addBlank(kind, name);
        drawCard(v);
        F.changed();
      });
    }
    drawCard(v);
    drawUsed(v);
  }

  function drop(pid) {
    F.draft.profiles = F.draft.profiles.filter(function (p) { return p.id !== pid; });
  }

  function syncRules(v) {
    var input = v.body.querySelector('[data-name]');
    if (input && document.activeElement !== input) input.value = F.profile(v.pid).name || '';
    v.card.sync();
    drawUsed(v);
  }

  function refusedName(v, at) {
    if (at.profile === undefined || String(at.profile) !== String(v.pid)) return;
    var input = v.body.querySelector('[data-name]');
    if (!input) return;
    input.setAttribute('aria-invalid', 'true');
    v.el.scrollTop = 0;
    input.focus({ preventScroll: true });
  }

  F.register('rules', {
    title: function (v) { var p = F.profile(v.arg); return p ? label(p) : 'Rules'; },
    exists: function (v) { return !!F.profile(v.arg) && !deleted[v.arg]; },
    draw: function (v) { v.pid = F.profile(v.arg).id; drawRules(v); },
    redraw: syncRules,
    shown: flash,
    refused: refusedName
  });

  F.register('new', {
    title: function () { return 'New rules'; },
    draw: function (v) {
      v.pid = v.state.pid && F.profile(v.state.pid) ? v.state.pid : addBlank('movie', '');
      drawRules(v);
    },
    redraw: function (v, why, ids) {
      if (ids && ids[v.pid] !== undefined) {
        v.pid = ids[v.pid];
        drawRules(v);
      } else if (F.profile(v.pid)) syncRules(v);
      else setTimeout(F.up, 0);
    },
    shown: function (v) {
      if (!window.matchMedia('(pointer: coarse)').matches) v.body.querySelector('[data-name]').focus({ preventScroll: true });
    },
    refused: refusedName,
    gone: function (v) {
      var profile = F.draft && F.profile(v.pid);
      if (!profile || !blank(profile)) return;
      drop(v.pid);
      F.changed();
    }
  });

  /* What a library's titles are fetched: its own choice, else what saving it will set. */
  function follows(entry, shows) {
    return entry.monitor_new || (F.data.follow_new ? (shows ? 'future' : 'none') : 'all');
  }

  F.rules = {
    follows: follows,
    users: users,
    named: named,
    label: label,
    starting: starting,
    deleted: function (id) { return !!deleted[id]; },
    edit: edit,
    use: use,
    useOwn: useOwn,
    remove: removeRules,
    shownGb: shownGb,
    typedMb: typedMb,
    languagePatch: languagePatch
  };
  F.rulesCard = rulesCard;
})();
