/**
 * panel/libraries/rules.js — the rules of a library or of a single title: the controls they are
 * changed with and a library's page around them. No set of rules is named on the page.
 *
 *   F.rules                 who uses which rules and the changes a control makes
 *   F.rulesForm({pid(), library}) → {quality, language, more, alerts, sync}
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var MINUTES = { movie: 120, tv: 45 };
  var MOST_WORDS = 100;
  var DEFAULTS = { movie: '1080p films', tv: '1080p TV' }; // the server's names for each kind's own
  var PAGES = { movie: 'films', tv: 'tv', anime: 'anime' };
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

  /* The library whose rules these are, or null for rules made for single titles and those no
     library uses. Where several share them, the one they were named after, else the first. */
  function owner(profile) {
    if (profile.for_titles) return null;
    var held = users(profile.id);
    var name = String(profile.name || '').trim();
    return held.filter(function (id) {
      var its = F.libraryName(id);
      return name === its || name.replace(/ \d+$/, '') === its;
    })[0] || held[0] || null;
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

  function languageName(value) {
    if (value === 'orig') return 'the original language';
    var found = LANGUAGES.filter(function (l) { return l[0] === value; })[0];
    return found ? found[1] : value;
  }

  /* The changes of choosing *value* in the language list. */
  function languagePatch(value) {
    var patch = { preferred_language: value && value !== 'orig' ? value : null, prefer_original_language: value === 'orig' };
    if (!value) patch.refuse_without_preferred = false;
    return patch;
  }

  /* The words of a comma separated line, each once. */
  function words(text) {
    var out = [];
    text.split(',').forEach(function (part) {
      var word = part.trim().slice(0, 100);
      if (word && !out.some(function (w) { return w.toLowerCase() === word.toLowerCase(); })) out.push(word);
    });
    return out.slice(0, MOST_WORDS);
  }

  function without(terms) {
    return terms.filter(function (t) { return t.trim().toLowerCase() !== 'remux'; });
  }

  /* Others than the library follow these rules too. */
  function shared(profile, libraryId) {
    return profile.for_titles || profile.titles.length || users(profile.id).some(function (id) { return id !== libraryId; });
  }

  /* The library's saved rules where only it used them, else a copy of the ones it has now. */
  function useOwn(libraryId) {
    var entry = F.library(libraryId);
    var now = F.profile(entry.profile_id);
    var stored = F.savedLibrary(libraryId);
    var was = stored && F.profile(stored.profile_id);
    entry.profile_id = was && !shared(was, libraryId) ? was.id
      : F.addProfile(Object.assign(fieldsOf(now), { kind: now.kind, for_library: libraryId }));
  }

  F.rules = {
    users: users,
    fieldsOf: fieldsOf,
    starting: starting,
    isDefault: function (profile) { return profile.name === DEFAULTS[profile.kind]; },
    useOwn: useOwn,
    shownGb: shownGb,
    typedMb: typedMb,
    languagePatch: languagePatch,
    words: words
  };

  function crossed(p) {
    return p.min_mb_per_min !== null && p.max_mb_per_min !== null && p.min_mb_per_min > p.max_mb_per_min;
  }

  F.checks.push(function (draft) {
    return draft.profiles.some(crossed) ? 'The smallest file is bigger than the largest.' : null;
  });

  /* Sizes that cannot be stored go back as they are saved, or they would hold up every later save. */
  F.rules.mendSizes = function () {
    F.draft.profiles.filter(crossed).forEach(function (p) {
      var saved = F.savedProfile(p.id);
      p.min_mb_per_min = saved ? saved.min_mb_per_min : null;
      p.max_mb_per_min = saved ? saved.max_mb_per_min : null;
    });
  };

  /* ── Rows ── */

  function row(label, sub, control) {
    var about = el('div', null, [el('div', 'setg-row-lbl', label), sub === null ? null : el('div', 'setg-row-sub', sub)]);
    return el('div', 'setg-row', [about, el('div', null, control || null)]);
  }

  function group(rows) { return el('div', 'gl-group', rows.filter(Boolean)); }

  /* The options of a choice that change with the rules. */
  function fill(select, list, value) {
    select.replaceChildren.apply(select, list.map(function (o) { return el('option', null, o[1], { value: o[0] }); }));
    select.value = String(value);
  }

  /* ── The controls of rules ── */

  /* *spec*: pid() the rules changed, library the id of the library they are changed from, or null. */
  function rulesForm(spec) {
    var libraryId = spec.library === undefined ? null : spec.library;
    var kind = F.profile(spec.pid()).kind;
    var list = F.data.qualities[kind];
    var bars = F.bars.of(list);
    var unit = kind === 'movie' ? 'film' : 'episode';

    function rules() { return F.profile(spec.pid()); }

    function change(patch, said, typed) {
      var profile = rules();
      if (!profile || Object.keys(patch).every(function (k) { return JSON.stringify(patch[k]) === JSON.stringify(profile[k]); })) return;
      Object.assign(profile, patch);
      F.changed(said, typed);
    }

    var quality = MM.controls.segments({
      label: 'Quality',
      options: F.bars.picks.map(function (p) { return [p.id, p.name]; }),
      onChange: function (id) {
        var name = F.bars.picks.filter(function (p) { return p.id === id; })[0].name;
        change(F.bars.pick(rules(), list, id), 'Quality is ' + name + '.');
      }
    });
    quality.el.classList.add('lb-seg');
    var qualityRow = row('Quality', '', quality.el);
    var qualitySub = MM.dom.q('.setg-row-sub', qualityRow);

    var lang = MM.controls.choice({
      label: 'Language',
      options: [['', 'Any'], ['orig', 'The original']].concat(LANGUAGES),
      value: '',
      onChange: function (value) {
        change(languagePatch(value), value ? 'Looked for in ' + languageName(value) + '.' : 'Any language is taken.');
      }
    });
    var languageRow = row('Language', null, lang.el);

    var steps = bars.map(function (bar, i) { return [String(i), bar.label]; });
    function ladder(label, field) {
      return MM.controls.choice({
        label: label,
        options: steps,
        value: '0',
        onChange: function (i) { change(F.bars.move(rules(), list, field, Number(i))); }
      });
    }
    var low = ladder('Lowest', 'min_quality');
    var high = ladder('Highest', 'max_quality');
    var enough = ladder('Good enough at', 'cutoff_quality');

    function tog(label, key, said) {
      return MM.controls.toggle({
        label: label,
        onChange: function (on) {
          var patch = {};
          patch[key] = on;
          change(patch, said && said[on ? 0 : 1]);
        }
      });
    }
    var better = tog('Keep looking for better', 'upgrades_allowed', ['Better copies are looked for.', 'The first good copy stays.']);
    var dolby = tog('Dolby Vision', 'dolby_vision_allowed', ['Dolby Vision is allowed.', 'Dolby Vision is left out.']);
    var only = tog('Only this language', 'refuse_without_preferred', ['Other languages are refused.', 'Other languages may be taken.']);
    var repaired = tog('Swap in repaired copies', 'upgrade_revisions');

    var refused = el('input', 'inp lb-words', null, {
      type: 'text', 'aria-label': 'Refused words, with commas', placeholder: 'None', autocomplete: 'off', spellcheck: 'false', 'data-changes': ''
    });
    refused.addEventListener('change', function () {
      var next = words(refused.value);
      if (refused.value !== rules().refused_terms.join(', ')) change({ refused_terms: next });
    });

    var notSize = '';
    function size(label, field) {
      var input = el('input', 'inp inp--num', null, {
        type: 'text', inputmode: 'decimal', autocomplete: 'off', placeholder: 'Any', 'aria-label': label + ', in GB', 'data-changes': ''
      });
      var was = null; // the limit as the typing began
      input.addEventListener('focus', function () { was = rules()[field]; });
      input.addEventListener('input', function () {
        var saved = F.savedProfile(spec.pid());
        var mb = typedMb(input.value, kind, saved ? saved[field] : null);
        // "0" and "0." may yet become a size.
        notSize = mb === undefined && !/^\s*0*[.,]?0*\s*$/.test(input.value) ? label + ': that isn’t a size, so it stays as it was.' : '';
        var patch = {};
        patch[field] = mb === undefined ? was : mb;
        change(patch, null, true);
        showError();
      });
      input.addEventListener('blur', function () {
        if (typedMb(input.value, kind, null) === undefined) notSize = label + ': that isn’t a size, so it stays as it was.';
        sync();
      });
      return { el: input, box: el('div', 'thresh-field', [input, el('span', 'unit', 'GB')]), field: field };
    }
    var largest = size('Largest file', 'max_mb_per_min');
    var smallest = size('Smallest file', 'min_mb_per_min');
    var sizeError = el('p', 'gl-note gl-amber', null, { role: 'alert' });

    function showError() {
      var profile = rules();
      var bad = profile.min_mb_per_min !== null && profile.max_mb_per_min !== null && profile.min_mb_per_min > profile.max_mb_per_min;
      sizeError.textContent = bad ? 'The smallest is bigger than the largest.' : notSize;
      sizeError.hidden = !sizeError.textContent;
      [largest, smallest].forEach(function (s) { s.el.setAttribute('aria-invalid', String(bad)); });
    }

    var rulesOfRow = null;
    var sameChoice = null;
    if (libraryId !== null) {
      sameChoice = MM.controls.choice({
        label: 'Use the rules of',
        options: [['own', F.libraryName(libraryId)]],
        value: 'own',
        onChange: function (value) {
          if (value === 'own') useOwn(libraryId);
          else F.library(libraryId).profile_id = F.profile(value).id;
          F.changed();
        }
      });
      rulesOfRow = row('Use the rules of', 'They change together.', sameChoice.el);
    }

    var enoughRow = row('Good enough at', null, enough.el);
    var onlyRow = row('Only this language', 'Others are refused, even if nothing else turns up.', only.el);
    var more = [
      el('h3', 'yo-group__head', 'Quality'),
      group([
        row('Lowest', null, low.el),
        row('Highest', null, high.el),
        row('Keep looking for better', null, better.el),
        enoughRow,
        row('Dolby Vision', 'Turn it off if ' + (kind === 'movie' ? 'films' : 'shows') + ' look green or purple.', dolby.el),
        onlyRow,
        row('Refused words', 'A copy with one of these in its name is never taken.', refused),
        row('Largest file', kind === 'movie' ? 'For a two-hour film.' : 'For a 45-minute episode.', largest.box),
        row('Smallest file', 'Very small ones are often bad copies.', smallest.box),
        row('Swap in repaired copies', 'When the people who made a faulty copy put out a fixed one.', repaired.el),
        rulesOfRow
      ]),
      sizeError
    ];

    var alerts = el('div', 'lb-alerts');

    function tightLimit(profile) {
      var taken = F.effect.reach(profile, list);
      var top = taken && taken.open[taken.open.length - 1];
      if (profile.max_mb_per_min === null || !top || profile.max_mb_per_min >= top.mb_min[0]) return '';
      return 'Files over ' + shownGb(profile.max_mb_per_min, kind) + ' GB for ' + (kind === 'movie' ? 'two hours' : 'a 45-minute episode') +
        ' are refused, so ' + F.qualityName(top.name) + ' won’t come.';
    }

    function untouchedNote(profile) {
      var from = F.bars.index(bars, profile.min_quality);
      var to = F.bars.index(bars, profile.max_quality);
      var inside = bars.slice(from, to + 1).some(function (bar) { return bar.names.every(F.effect.untouched); });
      if (!F.effect.refusesUntouched(profile) || !inside) return '';
      var lost = F.effect.untouched(profile.max_quality) ? profile.max_quality
        : profile.upgrades_allowed && F.effect.untouched(profile.cutoff_quality) ? profile.cutoff_quality : '';
      return 'Untouched copies are refused: “remux” is a refused word' + (lost ? ', so ' + F.qualityName(lost) + ' won’t come.' : '.');
    }

    var toldAlerts = null;
    function paintAlerts(profile) {
      var found = [];
      var others = libraryId === null ? [] : users(profile.id).filter(function (id) { return id !== libraryId; }).map(F.libraryName);
      if (libraryId !== null && profile.titles.length) others.push(F.plural(profile.titles.length, 'title'));
      if (libraryId !== null && (others.length || profile.for_titles)) {
        found.push({
          title: 'Shared rules',
          text: others.length ? 'Shared with ' + F.join(others) + '. A change here changes them too.'
            : 'These were made for single titles. A change here changes them too.',
          action: { label: 'Use its own', changes: true, onPress: function () { useOwn(libraryId); F.changed(); } }
        });
      }
      var tight = tightLimit(profile);
      if (tight) {
        found.push({ title: 'Size limit', text: tight,
          action: { label: 'Remove the limit', changes: true, onPress: function () { change({ max_mb_per_min: null }); } } });
      }
      var skipped = untouchedNote(profile);
      if (skipped) {
        found.push({ title: 'Untouched copies', text: skipped,
          action: { label: 'Allow them', changes: true, onPress: function () { change({ refused_terms: without(rules().refused_terms) }); } } });
      }
      var signature = JSON.stringify(found.map(function (f) { return f.text; }));
      if (signature === toldAlerts) return;
      toldAlerts = signature;
      alerts.replaceChildren.apply(alerts, found.map(MM.parts.note));
    }

    function caption(profile) {
      var cost = F.effect.copySize(profile, list, MINUTES[kind]);
      var out = F.qualityName(profile.max_quality) + ' at most' +
        (cost ? ', ' + cost.replace(/^About /, '') + ' a ' + unit : ', and nothing in this range can be taken');
      return F.bars.pickOf(profile) ? out : 'Your own. ' + out;
    }

    function syncRulesOf(profile) {
      var of = owner(profile);
      var mine = of === libraryId;
      var choices = F.draft.profiles.filter(function (p) {
        var theirs = owner(p);
        return p.kind === kind && theirs !== null && theirs !== libraryId;
      });
      var options = [['own', F.libraryName(libraryId)]].concat(choices.map(function (p) {
        return [String(p.id), F.libraryName(owner(p))];
      }));
      if (!mine && of === null) options.push([String(profile.id), 'Made for single titles']);
      fill(sameChoice.el, options, mine ? 'own' : String(profile.id));
      rulesOfRow.hidden = !choices.length;
    }

    function sync() {
      var profile = rules();
      if (!profile) return;
      var chosen = F.bars.pickOf(profile);
      quality.set(chosen ? chosen.id : null);
      qualitySub.textContent = caption(profile);

      var value = language(profile);
      if (value && !Array.prototype.some.call(lang.el.options, function (o) { return o.value === value; })) {
        lang.el.appendChild(el('option', null, value, { value: value }));
      }
      lang.set(value);
      onlyRow.hidden = !value;
      only.set(profile.refuse_without_preferred);
      MM.dom.q('.setg-row-lbl', onlyRow).textContent = value === 'orig' ? 'Only the original language' : 'Only ' + languageName(value);

      var at = [F.bars.index(bars, profile.min_quality), F.bars.index(bars, profile.cutoff_quality), F.bars.index(bars, profile.max_quality)];
      low.set(String(at[0]));
      high.set(String(at[2]));
      fill(enough.el, steps.slice(at[0], at[2] + 1), at[1]);
      better.set(profile.upgrades_allowed);
      enoughRow.hidden = !profile.upgrades_allowed;
      dolby.set(profile.dolby_vision_allowed);
      repaired.set(profile.upgrade_revisions);
      if (document.activeElement !== refused) refused.value = profile.refused_terms.join(', ');
      [largest, smallest].forEach(function (s) {
        if (document.activeElement !== s.el) s.el.value = shownGb(profile[s.field], kind);
      });
      showError();
      if (libraryId !== null) syncRulesOf(profile);
      paintAlerts(profile);
    }

    return { quality: qualityRow, language: languageRow, more: more, alerts: alerts, sync: sync };
  }

  F.rulesForm = rulesForm;

  /* ── A library's page ── */

  var posters = {}; // by kind: the titles that take most room, asked for once

  function paintStrip(strip, kind, most) {
    if (!posters[kind]) {
      posters[kind] = MM.api.get('/api/dashboard/heaviest?kind=' + kind + '&limit=6').then(function (got) {
        return (got.items || []).map(function (i) { return i.poster_url; }).filter(Boolean);
      }, function () {
        delete posters[kind];
        return [];
      });
    }
    posters[kind].then(function (urls) {
      strip.replaceChildren.apply(strip, urls.slice(0, most || 6).map(function (url) {
        return el('span', 'gl-poster', el('img', null, null, { src: url.replace('w=100', 'w=300'), alt: '', loading: 'lazy', 'data-broken-on-error': '' }));
      }));
    });
  }

  function more(content) {
    var fold = el('div', 'gl-fold', el('div', null, content));
    fold.inert = true;
    return [el('button', 'gl-more', 'More', { type: 'button', 'aria-expanded': 'false' }), fold];
  }
  F.more = more;

  function kindOf(v) {
    var entry = F.library(v.arg);
    if (entry) return entry.kind;
    var listed = F.libs.listed(v.arg);
    return (listed && listed.suggested_kind) || 'tv';
  }

  /* The folder where this library's files are, typed in a dialog and saved by its Save. */
  function askFolder(id) {
    var places = MM.panel.places;
    var input = el('input', 'gl-field', null, { type: 'text', 'aria-label': 'Folder', autocomplete: 'off', spellcheck: 'false' });
    input.value = places.folderOf(id);
    MM.parts.sheet({
      title: 'Folder of ' + F.libraryName(id),
      text: 'As mediaman sees it. Plex may see it at another path. Leave it empty and nothing in this library is evicted.',
      body: [input]
    }, function () {
      var path = input.value.trim();
      if (path && path.charAt(0) !== '/') {
        input.classList.add('is-wrong');
        return false;
      }
      var was = places.folderOf(id);
      if (path === was) return true;
      var followed = F.libs.matches(id);
      places.setFolder(id, path, { said: path ? F.libraryName(id) + ' is in ' + path : 'Folder cleared' }).then(function (result) {
        // New titles went where the files are, so they go on doing so.
        if (result.saved && followed) F.libs.follow(id);
      });
      return true;
    });
  }

  function folderRow(v) {
    var value = el('span', 'gl-row__v');
    var button = el('button', 'gl-row', [el('span', 'gl-row__t', 'Folder'), value], { type: 'button' });
    button.appendChild(MM.dom.icon('i-chevron-right'));
    button.addEventListener('click', function () { askFolder(v.arg); });
    return { el: button, value: value };
  }

  var checks = {}; // by library and path: what mediaman says of the folder

  /* Whether the note on top already says this folder is away or gone. */
  function told(id, path) {
    var entry = F.engine && F.library(id);
    var at = entry && F.libs.folder(entry);
    return !!(at && at.root && at.path === path && (at.root.away || at.root.exists !== true));
  }

  function paintWarnings(v) {
    var places = MM.panel.places;
    var path = places.folderOf(v.arg);
    var key = v.arg + '\n' + path;
    if (!checks[key]) {
      checks[key] = places.check(v.arg, path).then(function (got) {
        return { note: got.note.text, rest: [got.warning, got.deletes].filter(Boolean) };
      });
      // Told again when the page is come to anew, as a disk may be back.
      checks[key].then(function () { setTimeout(function () { delete checks[key]; }, 30000); });
    }
    checks[key].then(function (got) {
      var texts = (told(v.arg, path) ? [] : [got.note]).concat(got.rest).filter(Boolean);
      v.warnings.replaceChildren.apply(v.warnings, texts.map(function (t) { return el('p', 'gl-note gl-amber', t); }));
    });
  }

  function lead(v) {
    var disks = MM.panel.disks;
    var data = disks.data();
    var kind = kindOf(v);
    var figures = data && data.storage && data.storage.kinds && data.storage.kinds[kind];
    var head = v.lead.querySelector('h3');
    var line = v.lead.querySelector('p');
    var noun = kind === 'movie' ? 'film' : 'show';
    head.textContent = figures && figures.titles !== undefined ? F.plural(figures.titles, noun) : F.libraryName(v.arg);
    var disk = MM.panel.places.folderOf(v.arg) ? disks.of(MM.panel.places.folderOf(v.arg)) : null;
    var text = '';
    if (disk && figures) {
      var mates = MM.panel.places.lookedAfter().filter(function (id) {
        return id !== v.arg && MM.panel.places.folderOf(id) && disks.of(MM.panel.places.folderOf(id)) === disk;
      }).map(F.libraryName);
      text = disks.size(figures.size_bytes) + ' on a ' + disks.size(disk.total_bytes) + ' disk' +
        (mates.length ? ', shared with ' + F.join(mates) : '') + '. ';
    }
    line.textContent = text;
    var go = el('button', 'gl-link lb-in', 'See what is on it', { type: 'button', 'data-you-go': 'storage/' + PAGES[kind] });
    if (disk) line.appendChild(go);
  }

  F.paintStrip = paintStrip;

  F.register('library', {
    title: function (v) { return F.data ? F.libraryName(v.arg) : 'Libraries'; },
    exists: function (v) { return F.libs.has(v.arg); },
    build: function (v) {
      var id = v.arg;
      // One Plex does not list and that is not set up has no quality and nowhere for new titles.
      v.extra = !F.libs.listed(id) && !F.library(id);
      if (!v.extra && F.libs.setUp(id)) F.marks[id] = F.marked(F.library(id));
      v.form = v.extra ? null : rulesForm({ pid: function () { var e = F.library(id); return e && e.profile_id; }, library: id });
      v.lead = el('div', 'gl-lead', [el('h3'), el('p')]);
      v.strip = el('div', 'lb-strip', null, { 'aria-hidden': 'true' });
      v.setup = el('div', 'lb-alerts');
      v.folders = v.extra ? null : F.folderBlock(id);
      var tick = MM.controls.toggle({
        label: 'Look after this library',
        onChange: function (on) {
          MM.panel.places.look(id, on, { control: { el: tick.el, rest: tick.rest, set: function (ids) { tick.set(ids.map(String).indexOf(id) !== -1); } } });
        }
      });
      v.tick = tick;
      v.folder = folderRow(v);
      v.warnings = el('div', 'lb-warnings', null, { role: 'status' });
      var rows = [row('Look after this library', 'Off, nothing in it is ever evicted.', tick.el)];
      if (v.form) rows.push(v.form.quality, v.form.language);
      rows.push(v.folder.el);
      var parts = [v.setup];
      if (v.form) parts.push(v.form.alerts);
      if (v.folders) parts.push(v.folders.alerts);
      parts.push(v.lead, v.strip, group(rows), v.warnings);
      if (v.form) {
        parts.push(el('p', 'gl-note', 'Nothing you have is deleted for a better copy until that copy is in place.'));
        parts = parts.concat(more(v.form.more.concat(v.folders.content)));
      }
      v.body.textContent = '';
      parts.forEach(function (p) { v.body.appendChild(p); });
      v.toldSetup = null;
      paintStrip(v.strip, kindOf(v));
    },
    sync: function (v) {
      var id = v.arg;
      var on = MM.panel.places.selected(id);
      v.tick.set(on);
      v.strip.classList.toggle('is-off', !on);
      lead(v);
      v.folder.value.textContent = MM.panel.places.folderOf(id) || 'Not set';
      paintWarnings(v);
      if (v.extra) return;
      var entry = F.library(id);
      if (!entry || !F.profile(entry.profile_id)) {
        // Discarded, or gone at a read: it is set up anew.
        v.built = false;
        F.libs.setUp(id);
        entry = F.library(id);
        if (!entry) return;
        F.marks[id] = F.marked(entry);
        this.build(v);
        v.built = true;
        this.sync(v);
        return;
      }
      var unset = !F.savedLibrary(id);
      if (unset !== v.toldSetup) {
        v.toldSetup = unset;
        v.setup.replaceChildren.apply(v.setup, unset ? [MM.parts.note({
          title: 'Not set up yet',
          text: 'Nothing is downloaded for it until it is set up.',
          action: { label: 'Set up', changes: true, onPress: function () { F.save(true); } }
        })] : []);
      }
      v.form.sync();
      v.folders.sync();
    },
    leave: function (v) {
      var id = v.arg;
      var entry = !v.extra && F.draft && F.library(id);
      if (F.draft) F.rules.mendSizes();
      if (!entry || F.savedLibrary(id)) return;
      // A set-up nobody changed, or one that has no folder to be stored with, is not kept.
      var lost = !entry.root_folder_id && !entry.new_folder;
      if (!lost && F.marked(entry) !== F.marks[id]) return;
      F.libs.drop(id);
      delete F.marks[id];
      v.built = false;
    }
  });
})();
