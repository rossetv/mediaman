/**
 * settings/engine_profiles.js — the Quality profiles section: the engine's quality profiles,
 * and what each Plex library gives the titles added to it.
 *
 * Each form saves on its own through /api/engine; every field sits in an .inline-form or a
 * .tv-list, which the save bar leaves alone. The module starts itself as its script loads and
 * reads its lists each time the section is shown.
 *
 * Cross-module dependencies:
 *   MM.api, MM.dom (el, icon, focusStillIn), MM.settings.rows, window.UIFeedback
 *
 * Exposes:
 *   MM.settings.engineProfiles.profileBody(values, isNew)  — the request body, or the refusal
 *   MM.settings.engineProfiles.libraryBody(values, profiles, roots)
 *   MM.settings.engineProfiles.summary(profile)
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};
  if (MM.settings.engineProfiles) return;

  var LANGUAGES = [
    ['en', 'English'], ['fr', 'French'], ['de', 'German'], ['es', 'Spanish'], ['it', 'Italian'],
    ['pt', 'Portuguese'], ['nl', 'Dutch'], ['ru', 'Russian'], ['pl', 'Polish'], ['ja', 'Japanese'],
    ['ko', 'Korean'], ['zh', 'Chinese'], ['hi', 'Hindi'], ['sv', 'Swedish'], ['da', 'Danish'],
    ['fi', 'Finnish'], ['no', 'Norwegian'], ['cs', 'Czech'], ['hu', 'Hungarian'], ['tr', 'Turkish'],
    ['el', 'Greek'], ['he', 'Hebrew'], ['ar', 'Arabic'], ['th', 'Thai'], ['uk', 'Ukrainian'],
    ['ro', 'Romanian'], ['ta', 'Tamil'], ['te', 'Telugu'],
  ];
  var KIND_WORDS = { movie: 'Movies', tv: 'TV', anime: 'Anime' };
  var DEFAULTS = { min: 'HDTV-720p', cutoff: 'WEBDL-1080p', max: 'Bluray-1080p' };

  /* ── what is sent, worked out from what the form holds ── */

  function languageName(code) {
    for (var i = 0; i < LANGUAGES.length; i++) if (LANGUAGES[i][0] === code) return LANGUAGES[i][1];
    return code;
  }

  // '' is no limit; anything else is a number of MB a minute, 0 or more.
  function size(text) {
    text = String(text == null ? '' : text).trim();
    if (!text) return null;
    var n = Number(text);
    return isFinite(n) && n >= 0 ? n : NaN;
  }

  // A profile's body from the form's values, or { error, field } in words for the person.
  // *ranks* maps each of the kind's qualities to its tier, as the server ranks them; two
  // qualities in one tier (WEBRip and WEBDL of a resolution) are level. A new profile leaves out what has no value;
  // an edit sends it as null to clear it, and never sends the kind, which a profile keeps.
  function profileBody(v, isNew, ranks) {
    var name = String(v.name || '').trim();
    if (!name) return { error: 'Give the profile a name.', field: 'name' };
    // With upgrades off the ceiling means nothing, so it follows the maximum and is never in the way.
    var cutoffQuality = v.upgrades_allowed ? v.cutoff_quality : v.max_quality;
    var at = function (q) { return (ranks || {})[q]; };
    if (at(v.min_quality) > at(v.max_quality)) {
      return { error: 'The minimum quality is above the maximum.', field: 'min_quality' };
    }
    if (at(cutoffQuality) < at(v.min_quality) || at(cutoffQuality) > at(v.max_quality)) {
      return { error: 'Upgrade until must sit between the minimum and the maximum quality.', field: 'cutoff_quality' };
    }
    var low = size(v.min_mb_per_min), high = size(v.max_mb_per_min);
    if (low !== low) return { error: 'A size is a number of MB a minute, 0 or more.', field: 'min_mb_per_min' };
    if (high !== high) return { error: 'A size is a number of MB a minute, 0 or more.', field: 'max_mb_per_min' };
    if (low !== null && high !== null && low > high) {
      return { error: 'The smallest size is above the largest.', field: 'min_mb_per_min' };
    }
    var seen = {};
    var terms = (v.refused_terms || []).map(function (t) { return String(t).trim(); }).filter(function (t) {
      var key = t.toLowerCase();
      if (!t || seen[key]) return false;
      seen[key] = true;
      return true;
    });
    var body = {
      name: name,
      min_quality: v.min_quality,
      cutoff_quality: cutoffQuality,
      max_quality: v.max_quality,
      upgrades_allowed: !!v.upgrades_allowed,
      dolby_vision_allowed: !!v.dolby_vision_allowed,
      preferred_language: v.preferred_language || null,
      refused_terms: terms,
      min_mb_per_min: low,
      max_mb_per_min: high,
    };
    if (isNew) {
      body.kind = v.kind;
      ['preferred_language', 'min_mb_per_min', 'max_mb_per_min'].forEach(function (k) {
        if (body[k] === null) delete body[k];
      });
    }
    return { body: body };
  }

  // The server's refusal of the bounds is worded for code, not people.
  function profileRefusal(err) {
    if (err && err.error === 'invalid_profile') {
      var said = (err.data && err.data.message) || '';
      if (/mb_per_min/.test(said)) return 'The smallest size is above the largest.';
      if (/bounds/.test(said)) return 'Upgrade until must sit between the minimum and the maximum quality.';
      return 'One of the qualities is not one the engine knows. Pick another.';
    }
    return MM.api.messageOf(err, 'Couldn’t save the profile. Try again.');
  }

  function titlesOf(kind) { return kind === 'movie' ? 'movie' : 'tv'; }

  function fitsProfile(kind, profile) { return !!profile && profile.kind === titlesOf(kind); }

  function fitsRoot(kind, root) {
    if (!root) return false;
    return kind === 'movie' ? root.kind === 'movie' : root.kind === 'tv' || root.kind === 'anime';
  }

  function byId(list, id) {
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  // A library's whole record, as a save replaces it: a profile or folder that does not fit the
  // kind is left out rather than refused, and a film library is never "new episodes only".
  function libraryBody(v, profiles, roots) {
    var kind = v.kind;
    var profileId = v.profile_id == null || v.profile_id === '' ? null : Number(v.profile_id);
    var rootId = v.root_folder_id == null || v.root_folder_id === '' ? null : Number(v.root_folder_id);
    if (profileId !== null && !fitsProfile(kind, byId(profiles, profileId))) profileId = null;
    if (rootId !== null && !fitsRoot(kind, byId(roots, rootId))) rootId = null;
    var monitor = v.monitor_new || 'all';
    if (kind === 'movie' && monitor === 'future') monitor = 'all';
    return {
      kind: kind,
      profile_id: profileId,
      root_folder_id: rootId,
      series_type_default: kind === 'movie' ? 'standard' : (v.series_type_default || (kind === 'anime' ? 'anime' : 'standard')),
      monitor_new: monitor,
    };
  }

  function summary(p) {
    var bits = [p.min_quality === p.max_quality ? p.min_quality : p.min_quality + ' to ' + p.max_quality];
    bits.push(p.upgrades_allowed ? 'upgrades until ' + p.cutoff_quality : 'no upgrades');
    if (!p.dolby_vision_allowed) bits.push('no Dolby Vision');
    if (p.preferred_language) bits.push(languageName(p.preferred_language));
    var low = p.min_mb_per_min, high = p.max_mb_per_min;
    if (low != null && high != null) bits.push(low + '–' + high + ' MB a minute');
    else if (low != null) bits.push('at least ' + low + ' MB a minute');
    else if (high != null) bits.push('at most ' + high + ' MB a minute');
    if (p.refused_terms && p.refused_terms.length) {
      bits.push(p.refused_terms.length === 1 ? '1 refused term' : p.refused_terms.length + ' refused terms');
    }
    var text = bits.join(' · ');
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  function monitorWords(kind, monitor) {
    if (monitor === 'none') return 'not searched for';
    if (kind === 'movie') return 'searched for when added';
    return monitor === 'future' ? 'new episodes only' : 'every episode';
  }

  /* ── small parts ── */

  var el = function (tag, cls, content, attrs) { return MM.dom.el(tag, cls, content, attrs); };
  var uid = 0;
  function nextId() { return 'engm-p' + (++uid); }

  function button(text, kind, press) {
    var b = el('button', 'btn btn--' + kind + ' btn--sm', text);
    b.type = 'button';
    b.addEventListener('click', press);
    return b;
  }

  function iconButton(icon, tip, kind, press) {
    var b = button('', kind, press);
    b.classList.add('btn--icon');
    b.setAttribute('title', tip);
    b.appendChild(MM.dom.icon(icon));
    return b;
  }

  function setBusy(b, text) {
    b.setAttribute('aria-disabled', text ? 'true' : 'false');
    if (text) { b.dataset.label = b.textContent; b.textContent = text; }
    else if (b.dataset.label) b.textContent = b.dataset.label;
  }

  function isBusy(b) { return b.getAttribute('aria-disabled') === 'true'; }

  function field(label, control, sub, optional) {
    var id = control.id || (control.id = nextId());
    var lbl = el('label', 'fld-lbl', label);
    lbl.setAttribute('for', id);
    if (optional) { lbl.appendChild(document.createTextNode(' ')); lbl.appendChild(el('span', 'opt', 'optional')); }
    var box = el('div', 'fld', [lbl, control]);
    if (sub) {
      var note = el('div', 'fld-sub', sub);
      note.id = id + '-sub';
      control.setAttribute('aria-describedby', note.id);
      box.appendChild(note);
    }
    return box;
  }

  function select(options, value) {
    var s = el('select', 'inp inp--fluid');
    fill(s, options, value);
    return s;
  }

  function fill(s, options, value) {
    s.replaceChildren();
    options.forEach(function (o) {
      var opt = el('option', '', o[1]);
      opt.value = o[0];
      s.appendChild(opt);
    });
    s.value = value;
    if (s.value !== value && options.length) s.value = options[0][0];
  }

  function input(type, value, attrs) {
    var i = el('input', 'inp inp--fluid', null, attrs);
    i.type = type;
    i.value = value == null ? '' : String(value);
    i.autocomplete = 'off';
    return i;
  }

  // A switch drawn as the page's others, but saved with its form, not the save bar.
  function toggle(label, sub, on) {
    var id = nextId();
    var sw = el('span', 'tog' + (on ? ' on' : ''), null, {
      role: 'switch', tabindex: '0', 'aria-checked': on ? 'true' : 'false',
      'aria-labelledby': id, 'aria-describedby': id + '-sub',
    });
    function flip() {
      var now = sw.getAttribute('aria-checked') !== 'true';
      sw.setAttribute('aria-checked', now ? 'true' : 'false');
      sw.classList.toggle('on', now);
      if (sw.onflip) sw.onflip(now);
    }
    sw.addEventListener('click', flip);
    sw.addEventListener('keydown', function (e) {
      if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); }
    });
    var row = el('div', 'engm-switch', [
      el('div', '', [el('div', 'setg-row-lbl', label, { id: id }), el('div', 'setg-row-sub', sub, { id: id + '-sub' })]),
      sw,
    ]);
    return { row: row, sw: sw, on: function () { return sw.getAttribute('aria-checked') === 'true'; } };
  }

  // Refused terms as chips, each with its own remove, and a field that adds one on Enter or a comma.
  function termsField(terms) {
    var list = terms.slice();
    var chips = el('ul', 'engm-chips');
    var typed = input('text', '', { maxlength: '100', placeholder: 'Add a term, then Enter' });
    var addBtn = button('Add', 'ghost', add);
    function draw() {
      chips.replaceChildren();
      list.forEach(function (term, i) {
        var x = el('button', 'engm-chip__x', MM.dom.icon('i-xmark'), { 'aria-label': 'Remove ' + term });
        x.type = 'button';
        x.addEventListener('click', function () {
          list.splice(i, 1);
          draw();
          typed.focus();
        });
        chips.appendChild(el('li', 'engm-chip', [el('span', '', term), x]));
      });
      chips.hidden = !list.length;
    }
    function add() {
      typed.value.split(',').forEach(function (part) {
        var t = part.trim();
        if (t && !list.some(function (x) { return x.toLowerCase() === t.toLowerCase(); })) list.push(t);
      });
      typed.value = '';
      draw();
      typed.focus();
    }
    typed.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(); }
    });
    draw();
    // The field is labelled first, then moved onto the line beside its Add button.
    var box = field('Refused terms', typed, 'A release whose name holds any of these is never grabbed.', true);
    var line = el('div', 'engm-term-add', [typed, addBtn]);
    box.insertBefore(line, box.querySelector('.fld-sub'));
    box.insertBefore(chips, line);
    return {
      box: box,
      // What is still typed but not yet added counts too.
      terms: function () { return list.concat(typed.value.split(',')); },
    };
  }

  function errLine() {
    var p = el('p', 'inline-form-msg err');
    p.setAttribute('role', 'alert');
    return p;
  }

  // Only one row asks at a time; one whose delete is under way is left to finish.
  function closeOtherAsks(li) {
    Array.prototype.forEach.call(document.querySelectorAll('.tv-sure'), function (other) {
      if (other.parentNode !== li && !other.querySelector('.btn--danger[aria-disabled="true"]')) other.remove();
    });
  }

  // Asks under a row before it is deleted; a refusal is said in its place.
  function ask(li, opener, words, yesLabel, run) {
    var shown = li.querySelector('.tv-sure');
    if (shown) { shown.querySelector('.btn--ghost').focus(); return; }
    closeOtherAsks(li);
    var sure = el('div', 'tv-sure', null, { role: 'alertdialog', 'aria-label': words });
    var yes = button(yesLabel, 'danger', go);
    var no = button('Cancel', 'ghost', cancel);
    var status = el('p', 'tv-err');
    status.setAttribute('role', 'alert');
    sure.appendChild(el('p', '', words));
    sure.appendChild(el('div', '', [no, yes]));
    sure.appendChild(status);
    function cancel() { sure.remove(); opener.focus(); }
    function go() {
      if (isBusy(yes)) return;
      setBusy(yes, 'Deleting…');
      status.textContent = '';
      run().catch(function (err) {
        setBusy(yes, '');
        status.textContent = err.words || MM.api.messageOf(err, 'Couldn’t delete it. Try again.');
      });
    }
    sure.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); cancel(); }
    });
    li.appendChild(sure);
    no.focus();
  }

  /* ── the section ── */

  var state = { profiles: [], qualities: { movie: [], tv: [] }, ranks: { movie: {}, tv: {} }, libraries: [], roots: [], plex: true };
  var profileWrap, libraryWrap, addBtn, fold;

  function options(kind) { return state.qualities[kind].map(function (q) { return [q, q]; }); }

  function pick(kind, wanted) {
    var names = state.qualities[kind];
    if (names.indexOf(wanted) !== -1) return wanted;
    return wanted === DEFAULTS.max ? names[names.length - 1] : names[0];
  }

  function profileForm(profile, done) {
    var isNew = !profile;
    var p = profile || {
      name: '', kind: 'tv', min_quality: pick('tv', DEFAULTS.min), cutoff_quality: pick('tv', DEFAULTS.cutoff),
      max_quality: pick('tv', DEFAULTS.max), upgrades_allowed: true, dolby_vision_allowed: true,
      preferred_language: null, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null,
    };
    var form = el('form', 'inline-form engm-form');
    form.noValidate = true;
    form.setAttribute('aria-label', isNew ? 'New quality profile' : 'Edit ' + p.name);

    var name = input('text', p.name, { maxlength: '100', placeholder: 'e.g. HD for TV' });
    var kind = select([['tv', 'TV and anime'], ['movie', 'Movies']], p.kind);
    if (!isNew) kind.disabled = true;
    var min = select(options(p.kind), p.min_quality);
    var cutoff = select(options(p.kind), p.cutoff_quality);
    var max = select(options(p.kind), p.max_quality);
    kind.addEventListener('change', function () {
      var k = kind.value;
      fill(min, options(k), pick(k, min.value));
      fill(cutoff, options(k), pick(k, cutoff.value));
      fill(max, options(k), pick(k, max.value));
    });
    var upgrades = toggle('Upgrades', 'Swap a file for a better one until it reaches Upgrade until.', p.upgrades_allowed);
    upgrades.sw.onflip = function (on) { cutoff.disabled = !on; };
    cutoff.disabled = !p.upgrades_allowed;
    var dv = toggle('Dolby Vision', 'Allow releases in Dolby Vision. Some players show them in odd colours.', p.dolby_vision_allowed);
    var language = select([['', 'No preference']].concat(LANGUAGES), p.preferred_language || '');
    var terms = termsField(p.refused_terms || []);
    var low = input('number', p.min_mb_per_min, { min: '0', step: 'any', inputmode: 'decimal', placeholder: 'No limit' });
    var high = input('number', p.max_mb_per_min, { min: '0', step: 'any', inputmode: 'decimal', placeholder: 'No limit' });
    var status = errLine();
    var save = el('button', 'btn btn--primary btn--sm', isNew ? 'Add profile' : 'Save profile');
    save.type = 'submit';
    var cancel = button('Cancel', 'ghost', function () { done(false); });
    var fields = { name: name, min_quality: min, cutoff_quality: cutoff, min_mb_per_min: low, max_mb_per_min: high };

    form.appendChild(el('div', 'fld-row', [field('Name', name), field('For', kind, isNew ? '' : 'A profile keeps the kind it was made for.')]));
    form.appendChild(el('div', 'fld-row engm-row3', [
      field('Minimum quality', min), field('Upgrade until', cutoff), field('Maximum quality', max),
    ]));
    form.appendChild(el('div', 'engm-switches', [upgrades.row, dv.row]));
    form.appendChild(el('div', 'fld-row', [field('Preferred language', language, 'Audio in this language wins when both are on offer.')]));
    form.appendChild(terms.box);
    form.appendChild(el('div', 'fld-row', [
      field('Smallest size', low, 'MB a minute of running time.', true),
      field('Largest size', high, 'MB a minute of running time.', true),
    ]));
    form.appendChild(el('div', 'inline-form-actions', [cancel, save, status]));

    form.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); done(false); }
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (isBusy(save)) return;
      Object.keys(fields).forEach(function (k) { fields[k].removeAttribute('aria-invalid'); });
      var made = profileBody({
        name: name.value, kind: kind.value, min_quality: min.value, cutoff_quality: cutoff.value,
        max_quality: max.value, upgrades_allowed: upgrades.on(), dolby_vision_allowed: dv.on(),
        preferred_language: language.value, refused_terms: terms.terms(),
        min_mb_per_min: low.value, max_mb_per_min: high.value,
      }, isNew, state.ranks[kind.value]);
      if (made.error) {
        status.textContent = made.error;
        fields[made.field].setAttribute('aria-invalid', 'true');
        fields[made.field].focus();
        return;
      }
      status.textContent = '';
      setBusy(save, 'Saving…');
      var sent = isNew ? MM.api.post('/api/engine/profiles', made.body)
        : MM.api.put('/api/engine/profiles/' + profile.id, made.body);
      sent.then(function (got) {
        setBusy(save, '');
        done(got.profile);
      }, function (err) {
        setBusy(save, '');
        status.textContent = profileRefusal(err);
        if (err.error === 'name_taken') { name.setAttribute('aria-invalid', 'true'); name.focus(); }
        MM.settings.rows.reveal(status);
      });
    });
    form.firstFocus = name;
    return form;
  }

  function profileRow(profile) {
    var li = el('li', 'tv-li');
    li.dataset.id = String(profile.id);
    var ico = el('span', 'tv-ico', MM.dom.icon('i-sliders'));
    var lbl = el('span', 'tv-lbl');
    var pill = el('span', 'pill');
    var sum = el('div', 'engm-sum');
    var txt = el('div', 'tv-txt', [el('div', 'engm-title', [lbl, pill]), sum]);
    var edit = iconButton('i-pencil', 'Edit', 'ghost', openEdit);
    var del = iconButton('i-trash-can', 'Delete', 'danger', function () {
      ask(li, del, 'Delete ' + profile.name + '? This cannot be undone.', 'Delete profile', function () {
        return MM.api.delete('/api/engine/profiles/' + profile.id).catch(function (err) {
          if (err.error === 'not_found') return;
          if (err.error === 'in_use') err.words = MM.api.messageOf(err, '') + ' Give them another profile first.';
          throw err;
        }).then(function () {
          state.profiles = state.profiles.filter(function (x) { return x.id !== profile.id; });
          MM.settings.rows.leave(li, {
            focusSelector: '.tv-acts .btn--danger', fallback: profileWrap,
            done: function () { if (!state.profiles.length) drawProfiles(); },
          });
          drawLibraries();
          window.UIFeedback.success(profile.name + ' is deleted.');
        });
      });
    });
    var acts = el('div', 'tv-acts', [edit, del]);
    li.appendChild(el('div', 'tv-in', [ico, txt, acts]));

    function paint() {
      lbl.textContent = profile.name;
      pill.className = 'pill pill--' + profile.kind;
      pill.textContent = profile.kind === 'movie' ? 'Movies' : 'TV';
      sum.textContent = summary(profile);
      edit.setAttribute('aria-label', 'Edit ' + profile.name);
      del.setAttribute('aria-label', 'Delete ' + profile.name);
    }
    paint();

    function openEdit() {
      var open = li.querySelector('.engm-form');
      if (open) { open.firstFocus.focus(); return; }
      var sure = li.querySelector('.tv-sure');
      if (sure) sure.remove();
      edit.setAttribute('aria-expanded', 'true');
      var form = profileForm(profile, function (saved) {
        form.remove();
        edit.setAttribute('aria-expanded', 'false');
        edit.focus();
        if (!saved) return;
        Object.assign(profile, saved);
        paint();
        drawLibraries();
        window.UIFeedback.success(profile.name + ' is saved.');
      });
      li.appendChild(form);
      form.firstFocus.focus();
    }
    return li;
  }

  function drawProfiles() {
    if (!state.profiles.length) {
      var box = el('div', 'tv-empty', [el('b', '', 'No profiles yet'), 'Add one, then pick it for a library below.']);
      profileWrap.replaceChildren(box);
      return;
    }
    var ul = el('ul', 'tv-list');
    state.profiles.forEach(function (p) { ul.appendChild(profileRow(p)); });
    profileWrap.replaceChildren(ul);
  }

  function openAdd() {
    if (MM.settings.rows.isOpen(fold)) {
      var open = fold.querySelector('.engm-form');
      if (open) open.firstFocus.focus();
      return;
    }
    var holder = document.getElementById('engm-profile-new');
    var form = profileForm(null, function (made) {
      addBtn.setAttribute('aria-expanded', 'false');
      addBtn.focus({ preventScroll: true });
      MM.settings.rows.close(fold, function () { holder.replaceChildren(); });
      if (!made) return;
      state.profiles.push(made);
      var ul = profileWrap.querySelector('.tv-list');
      if (!ul) { drawProfiles(); } else {
        var row = profileRow(made);
        ul.appendChild(row);
        MM.settings.rows.enter(row);
      }
      drawLibraries();
      window.UIFeedback.success(made.name + ' is added.');
    });
    holder.replaceChildren(form);
    addBtn.setAttribute('aria-expanded', 'true');
    MM.settings.rows.openInView(fold);
    form.firstFocus.focus({ preventScroll: true });
  }

  /* ── libraries ── */

  // What the profile list shows chosen: what is saved, or for a library not set up yet its
  // kind's default. *held* is the form's choice after a change of kind, null on opening it.
  function profileChoice(saved, fitting, held) {
    var standard = fitting.filter(function (p) { return p.default; })[0];
    var fallback = standard ? String(standard.id) : '';
    if (held === null) return saved.kind ? String(saved.profile_id || '') : fallback;
    return !held || fitting.some(function (p) { return String(p.id) === held; }) ? held : fallback;
  }

  function libraryForm(lib, done) {
    var s = lib.settings || {};
    var start = s.kind || lib.suggested_kind || 'tv';
    var form = el('form', 'inline-form engm-form');
    form.noValidate = true;
    form.setAttribute('aria-label', 'Settings for ' + (lib.title || 'this library'));
    var kind = select([['movie', 'Movies'], ['tv', 'TV'], ['anime', 'Anime']], start);
    var profile = select([], '');
    var root = select([], '');
    var seriesType = select([['standard', 'Standard'], ['anime', 'Anime (absolute numbers)']], s.series_type_default || 'standard');
    var monitor = select([], '');
    var profileBox = field('Quality profile', profile, ' ');
    var rootBox = field('Root folder', root, ' ');
    var typeBox = field('Series type', seriesType, 'How episodes of a new series are numbered.');
    var monitorBox = field('Search for', monitor);
    var status = errLine();
    var save = el('button', 'btn btn--primary btn--sm', 'Save');
    save.type = 'submit';
    var cancel = button('Cancel', 'ghost', function () { done(null); });

    function note(box, text, href, linkText) {
      var sub = box.querySelector('.fld-sub');
      sub.replaceChildren(text);
      if (href) { sub.appendChild(document.createTextNode(' ')); sub.appendChild(el('a', '', linkText, { href: href })); }
      sub.hidden = !text;
    }

    // The saved choices are offered first; after a change of kind, what the form holds.
    var first = true;
    function choices() {
      var k = kind.value;
      var profiles = state.profiles.filter(function (p) { return fitsProfile(k, p); });
      var roots = state.roots.filter(function (r) { return fitsRoot(k, r); });
      fill(profile, [['', 'None']].concat(profiles.map(function (p) { return [String(p.id), p.name]; })),
        profileChoice(s, profiles, first ? null : profile.value));
      fill(root, [['', 'None']].concat(roots.map(function (r) { return [String(r.id), r.path]; })),
        String(first ? s.root_folder_id || '' : root.value));
      note(profileBox, profiles.length ? '' : 'No ' + (k === 'movie' ? 'movie' : 'TV') + ' profile yet. Add one above.');
      var kindWord = k === 'tv' ? 'TV' : k === 'movie' ? 'movies' : 'anime';
      note(rootBox, roots.length ? '' : 'No folder for ' + kindWord + ' yet.', '/?you=settings/media', 'Add one in Media management');
      var monitors = k === 'movie'
        ? [['all', 'New movies when added'], ['none', 'Nothing']]
        : [['all', 'Every episode'], ['future', 'New episodes only'], ['none', 'Nothing']];
      fill(monitor, monitors, first ? s.monitor_new || 'all' : monitor.value);
      first = false;
      typeBox.hidden = k === 'movie';
    }
    kind.addEventListener('change', function () {
      if (kind.value !== 'movie') seriesType.value = kind.value === 'anime' ? 'anime' : 'standard';
      choices();
    });
    choices();

    form.appendChild(el('div', 'fld-row', [field('Kind', kind), profileBox]));
    form.appendChild(el('div', 'fld-row', [rootBox, monitorBox]));
    form.appendChild(el('div', 'fld-row', [typeBox]));
    form.appendChild(el('div', 'inline-form-actions', [cancel, save, status]));
    form.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); done(null); }
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (isBusy(save)) return;
      var body = libraryBody({
        kind: kind.value, profile_id: profile.value, root_folder_id: root.value,
        series_type_default: seriesType.value, monitor_new: monitor.value,
      }, state.profiles, state.roots);
      setBusy(save, 'Saving…');
      status.textContent = '';
      MM.api.put('/api/engine/libraries/' + encodeURIComponent(lib.plex_library_id), body).then(function (got) {
        setBusy(save, '');
        done(got.library.settings);
      }, function (err) {
        setBusy(save, '');
        status.textContent = MM.api.messageOf(err, 'Couldn’t save the library. Try again.');
        MM.settings.rows.reveal(status);
      });
    });
    form.firstFocus = kind;
    return form;
  }

  function librarySummary(lib) {
    var s = lib.settings;
    if (!s) return 'Not set up yet.';
    var profile = byId(state.profiles, s.profile_id);
    var root = byId(state.roots, s.root_folder_id);
    var kindWord = KIND_WORDS[s.kind] || s.kind;
    // A library named for its kind already says it.
    var named = (lib.title || '').toLowerCase().indexOf(s.kind === 'movie' ? 'movie' : s.kind) !== -1;
    return [
      named ? null : kindWord,
      profile ? profile.name : 'no profile',
      root ? root.path : 'no folder',
      monitorWords(s.kind, s.monitor_new),
    ].filter(Boolean).join(' · ');
  }

  function libraryRow(lib) {
    var li = el('li', 'tv-li');
    var name = lib.title || 'A library Plex no longer lists';
    var ico = el('span', 'tv-ico', MM.dom.icon(lib.type === 'movie' || (lib.settings && lib.settings.kind === 'movie') ? 'i-film' : 'i-tv'));
    var sum = el('div', 'engm-sum');
    var txt = el('div', 'tv-txt', [el('div', 'engm-title', el('span', 'tv-lbl', name)), sum]);
    var edit = iconButton('i-pencil', 'Edit', 'ghost', openEdit);
    edit.setAttribute('aria-label', 'Edit ' + name);
    li.appendChild(el('div', 'tv-in', [ico, txt, el('div', 'tv-acts', edit)]));
    function paint() {
      sum.textContent = librarySummary(lib);
      sum.classList.toggle('is-warn', !lib.settings);
    }
    paint();
    function openEdit() {
      var open = li.querySelector('.engm-form');
      if (open) { open.firstFocus.focus(); return; }
      edit.setAttribute('aria-expanded', 'true');
      var form = libraryForm(lib, function (saved) {
        form.remove();
        edit.setAttribute('aria-expanded', 'false');
        edit.focus();
        if (!saved) return;
        lib.settings = saved;
        paint();
        window.UIFeedback.success(name + ' is saved.');
      });
      li.appendChild(form);
      form.firstFocus.focus();
    }
    return li;
  }

  function drawLibraries() {
    if (!libraryWrap || !state.loaded) return;
    var parts = [];
    if (!state.plex) parts.push(MM.settings.rows.note('Plex can’t be reached, so only libraries set up before are shown.', 'err', load));
    if (!state.libraries.length) {
      parts.push(el('div', 'tv-empty', state.plex
        ? [el('b', '', 'No Plex libraries'), 'Connect Plex in Integrations to see its libraries here.']
        : [el('b', '', 'No libraries to show')]));
    } else {
      var ul = el('ul', 'tv-list');
      state.libraries.forEach(function (lib) { ul.appendChild(libraryRow(lib)); });
      parts.push(ul);
    }
    libraryWrap.replaceChildren.apply(libraryWrap, parts);
  }

  function load() {
    return Promise.all([
      MM.api.get('/api/engine/profiles'),
      MM.api.get('/api/engine/libraries'),
      MM.api.get('/api/engine/roots'),
    ]).then(function (got) {
      state.profiles = got[0].profiles;
      state.qualities = got[0].qualities;
      state.ranks = got[0].quality_ranks;
      state.libraries = got[1].libraries;
      state.plex = got[1].plex_available;
      state.roots = got[2].roots;
      state.loaded = true;
      drawProfiles();
      drawLibraries();
    }, function () {
      profileWrap.replaceChildren(MM.settings.rows.note('Couldn’t load the profiles.', 'err', load));
      libraryWrap.replaceChildren(MM.settings.rows.note('Couldn’t load the libraries.', 'err', load));
    });
  }

  function shown() {
    profileWrap = document.getElementById('engm-profile-list');
    libraryWrap = document.getElementById('engm-library-list');
    addBtn = document.getElementById('engm-add-profile');
    fold = document.getElementById('engm-profile-fold');
    if (!profileWrap || !libraryWrap) return;
    if (addBtn && !addBtn.dataset.bound) {
      addBtn.dataset.bound = '1';
      addBtn.setAttribute('aria-expanded', 'false');
      addBtn.setAttribute('aria-controls', 'engm-profile-fold');
      addBtn.addEventListener('click', openAdd);
    }
    // A form left open is kept, edits and all; else the lists are read again.
    if (profileWrap.querySelector('.engm-form, .tv-sure') || libraryWrap.querySelector('.engm-form') ||
        (fold && MM.settings.rows.isOpen(fold))) return;
    load();
  }

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group === 'settings' && d.view === 'settings/profiles') shown();
  });

  MM.settings.engineProfiles = { profileBody: profileBody, libraryBody: libraryBody, profileChoice: profileChoice, summary: summary };
})();
