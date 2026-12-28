/**
 * settings/savebar.js — sticky savebar, save submit, and reauth retry.
 *
 * Responsibilities:
 *   - Dirty-tracking listeners that toggle `.setg-savebar.on`
 *   - 422 / 403 / 429 response shaping into a one-line summary, and each refused
 *     field marked invalid with its reason beside it until it is edited
 *   - Number fields outside their min / max refused before anything is sent
 *   - PUT /api/settings submit handler with reauth retry
 *   - A stored secret whose field is emptied is removed only once confirmed,
 *     and one whose mask was edited is kept
 *   - What a save whose answer was lost may have stored stays unsaved until
 *     Save or Discard has asked the server what it has
 *   - Discard-confirm via UIFeedback, then the last saved values put back
 *     in place
 *
 * Cross-module dependencies:
 *   window.UIFeedback (confirm dialog, toast)
 *   MM.reauth         (core/reauth.js — centred reauth modal)
 *   MM.api            (core/api.js — told when edits are unsaved)
 *   MM.settings.diskThresholds / MM.settings.toggles / MM.settings.aiOptions
 *                     (Discard puts their state back; a save takes in what the server stored)
 *   MM.settings.integrations.paintTests (told of every edit, save and discard)
 *   MM.settings.integrations.recheck (told what a save has stored)
 *
 * Exposes:
 *   MM.settings.savebar.init({ getPayload, refreshOverviewHero })
 *   MM.settings.savebar.markDirty()
 *   MM.settings.savebar.isEdited(el)   — el differs, or may differ, from what was last saved
 *   MM.settings.savebar.isDirty()      — the bar is up: Settings holds edits not saved
 *   MM.settings.savebar.discardNow()   — puts back what was last saved, without asking; a Promise of
 *                                        {ok, message}, ok false where it could not. While a save is
 *                                        out it answers ok false with no message: that save sends
 *                                        nothing more, and the values are put back once it ends
 *   MM.settings.savebar.save(fromKeyboard) — the bar's Save, for a button elsewhere that saves the same
 *                                        edits; a Promise of {ok, message, partly}: ok once all it sent
 *                                        is stored (or there was nothing to send), else the words the bar
 *                                        says ('' where the person cancelled), partly where some of it was,
 *                                        unsure where it may have been with no answer; once stored, `sent`
 *                                        holds the keys sent and `sections` theirs, and `nothing` says
 *                                        that what was typed was put back rather than sent
 *   MM.settings.savebar.names()        — the sections with unsaved changes
 *   MM.settings.savebar.tellPage()     — a section with a bar of its own (settings/views.js) calls it
 *                                        when that bar changes: this one hides, its edits kept, while
 *                                        another is shown, and the page is told which is up
 *
 * `mm:settings-edited` on document says this bar has come up, changed or gone.
 *
 * `getPayload` is the function general.js exposes as collectSettings();
 * keeping the contract narrow lets the file render unit-friendly without
 * pulling in the rest of the settings page.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var savebar = null;

  var onEdit = function () {};
  var discardNow = function () {};
  var saveNow = function () {};
  var unsavedNames = function () { return []; };

  // Settings stays in the page once the pane has loaded it; its listeners on the document
  // answer only while it is on show.
  function shown() { return !MM.you || MM.you.shown('settings'); }

  function markDirty() {
    onEdit();
    paintTests();
  }

  // Each Test button says when it would test other values than those shown.
  function paintTests() {
    if (MM.settings.integrations) MM.settings.integrations.paintTests();
  }
  // A bar taken away slides down first, and is gone once that is done; the timer is for a page
  // whose animations do not run, such as a tab out of view.
  var leaveTimer = null;
  function endLeaving() {
    clearTimeout(leaveTimer);
    savebar.classList.remove('is-leaving');
  }
  function showBar(on) {
    var was = savebar.classList.contains('on');
    savebar.classList.toggle('on', on);
    if (on) endLeaving();
    else if (was) {
      savebar.classList.add('is-leaving');
      leaveTimer = setTimeout(endLeaving, 400);
    }
    tellPage();
    if (typeof CustomEvent === 'function' && document.dispatchEvent) {
      document.dispatchEvent(new CustomEvent('mm:settings-edited', {}));
    }
  }

  // The page is told while a bar is on show, with its height, so the toasts stand clear of it. An
  // attribute on html, as a :has() on the page restyles all of Watch at every change.
  function tellPage() {
    var root = document.documentElement;
    var own = document.querySelector('.stx-save--own:not([hidden])');
    if (savebar) savebar.hidden = !!own;
    var bar = own || savebar;
    if (bar && bar.classList.contains('on') && shown()) {
      root.setAttribute('data-save-bar', '');
      root.style.setProperty('--save-bar', bar.offsetHeight + 'px');
    } else root.removeAttribute('data-save-bar');
  }
  function markClean() { if (savebar) showBar(false); }

  // A refusal wraps the bar to more lines: its edge eases to the new height, not in one frame.
  // Told of the change before it is drawn (a resize observer is told after, and easing from there
  // loops it). Under reduced motion it is left to the text's fade.
  var barHeight = 0;
  var growing = null;
  function easeHeight() {
    var from = barHeight;
    var to = barHeight = savebar.offsetHeight;
    if (growing) return;
    if (!from || !to || from === to || !savebar.animate || !savebar.classList.contains('on')) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var tokens = window.getComputedStyle(document.documentElement);
    var mine = growing = savebar.animate(
      [{ height: from + 'px', overflowY: 'clip' }, { height: to + 'px', overflowY: 'clip' }],
      { duration: parseFloat(tokens.getPropertyValue('--dur')) * 1000, easing: tokens.getPropertyValue('--ease-out').trim() }
    );
    mine.onfinish = mine.oncancel = function () {
      if (growing !== mine) return;
      growing = null;
      barHeight = savebar.offsetHeight;
    };
  }

  // The last settings control the user edited, so focus lost to the hiding
  // bar can go back to where they were working.
  var lastEdited = null;

  // Focus on the body or in the bar is nobody's place; anywhere else is left alone.
  function focusLost() {
    var active = document.activeElement;
    return !active || active === document.body || !!(savebar && savebar.contains(active));
  }

  // A save or a discard leaves nothing in the bar to press. Only a keyboard press restores focus, since a
  // pointer user has no focus to lose and a refocus would scroll them back or
  // raise a phone keyboard. Focus already moved elsewhere is left alone; focus
  // lost to the body or the bar returns to the last edited control, or to the
  // page heading when that cannot take focus.
  function giveFocusBack(fromKeyboard) {
    if (!fromKeyboard || !focusLost()) return;
    if (lastEdited && document.body.contains(lastEdited) && !lastEdited.disabled) {
      lastEdited.focus();
      if (document.activeElement === lastEdited) return;
    }
    var heading = document.querySelector('.stx-sec.is-on .setg-block-hd h2');
    if (!heading) return;
    heading.setAttribute('tabindex', '-1');
    heading.focus();
  }

  function settleAfterHide(fromKeyboard) {
    markClean();
    giveFocusBack(fromKeyboard);
  }

  // The send-newsletter panel holds ephemeral recipient checkboxes, the
  // account forms (add user, password, email) and the TVs have their own
  // buttons, and a section with a bar of its own saves its own. None of them are
  // this bar's settings, so changes inside them must not mark dirty.
  function isSettingsInput(el) {
    return el.closest('.setg-pg') &&
      !el.closest('#newsletter-send-panel, .inline-form, .tv-list, [data-own-bar]');
  }

  // The values Discard goes back to: those on the page at load, then those of the last save.
  var saved = null;

  // What saves with no answer may have stored: by thing (see `things`), the value before the
  // first of them and the values they sent.
  var unsure = {};

  function isUnsure() { return Object.keys(unsure).length > 0; }

  // The settings of saves with no answer: their services are checked once it is known what is stored.
  var unchecked = [];

  function recheck(keys) {
    if (MM.settings.integrations) MM.settings.integrations.recheck(unchecked.concat(keys), saved.values);
    unchecked = [];
  }

  function settingsControls() {
    return Array.prototype.filter.call(
      document.querySelectorAll('.setg-pg input[id], .setg-pg select[id], .setg-pg textarea[id]'),
      function (el) { return isSettingsInput(el) && !el.closest('#disk-threshold-rows'); }
    );
  }

  // What was typed for a mail provider that is not shown stays where it is, but it is not counted, checked
  // or sent: it counts again when that provider is shown.
  function isHeld(el) {
    var set = el.closest('.mail-set');
    return !!set && set.hidden;
  }

  function liveControls() {
    return settingsControls().filter(function (el) { return !isHeld(el); });
  }

  function valueOf(el) {
    return (el.type === 'checkbox' || el.type === 'radio') ? el.checked : el.value;
  }

  function isEdited(el) {
    return !!saved && !isHeld(el) && el.id in saved.values && (el.id in unsure || saved.values[el.id] !== valueOf(el));
  }

  // What the server sent for a control, which a browser going back to the page may have put typed text over.
  function servedValue(el) {
    if (el.type === 'checkbox' || el.type === 'radio') return el.defaultChecked;
    if (el.tagName === 'SELECT') {
      var chosen = el.querySelector('option[selected]') || el.querySelector('option');
      return chosen ? chosen.value : '';
    }
    // A served value its field cannot hold, such as a time written 9:00, shows as empty.
    return el.value === '' ? '' : el.defaultValue;
  }

  function snapshot(read) {
    var values = {};
    settingsControls().forEach(function (el) {
      values[el.id] = !read && saved && isHeld(el) && el.id in saved.values ? saved.values[el.id] : (read || valueOf)(el);
    });
    var disk = MM.settings.diskThresholds ? MM.settings.diskThresholds.state() : null;
    return { values: values, disk: disk };
  }

  // The settings that differ between two snapshots, by the key each is saved under.
  function changedKeys(from, to) {
    var keys = Object.keys(to.values).filter(function (id) { return to.values[id] !== from.values[id]; });
    if (!from.disk || !to.disk) return keys;
    if (from.disk.libs.slice().sort().join() !== to.disk.libs.slice().sort().join()) keys.push('plex_libraries');
    if (MM.settings.diskThresholds.changes(from.disk.disk, to.disk.disk)) keys.push('disk_thresholds');
    return keys;
  }

  // Each setting, with each library's selection and folder as one of its own.
  function things(snap) {
    return Object.assign({}, snap.values, snap.disk && MM.settings.diskThresholds.things(snap.disk));
  }

  function rememberUnsure(sent) {
    var was = things(saved);
    var now = things(sent);
    Object.keys(Object.assign({}, was, now)).forEach(function (key) {
      if (was[key] === now[key] && !unsure[key]) return;
      unsure[key] = unsure[key] || { old: was[key], sent: [] };
      unsure[key].sent.push(now[key]);
    });
    paintTests();
  }

  // `onto`, with the things of `mine` that are kept.
  function rebase(mine, onto, keep) {
    var values = {};
    Object.keys(onto.values).forEach(function (id) { values[id] = (keep(id) ? mine : onto).values[id]; });
    var disk = mine.disk && onto.disk && MM.settings.diskThresholds.rebase(mine.disk, onto.disk, keep);
    return { values: values, disk: disk };
  }

  // Puts `snap` on the page, under what was typed or clicked since `base` was read from it.
  function show(snap, base) {
    var page = snapshot();
    var was = things(base);
    var now = things(page);
    var next = rebase(page, snap, function (key) { return now[key] !== was[key]; });
    put(next.values);
    if (next.disk) MM.settings.diskThresholds.show(next.disk);
    paintTests();
  }

  // Whether more may be evicted with one value of a thing than with another.
  function evictsMore(key, to, from) {
    if (key.indexOf('lib:') === 0 || key.indexOf('path:') === 0) return !!to && !from;
    if (key === 'eviction_mode') return to === 'on' && from !== 'on';
    if (key === 'keep_free_gb' || key === 'daily_limit_gb') return Number(to) > Number(from);
    if (key === 'daily_limit_on' || key === 'evict_only_recoverable') return to === 'false' && from === 'true';
    return false;
  }

  // The server tells no secret, and keeps the stored one when it is sent a blank or masked field.
  function isSecret(key) {
    return !!document.querySelector('.inp-reveal[data-reveal-target="' + key + '"]');
  }

  // Asks the server to delete a secret: it takes an empty one as unchanged.
  var CLEAR_SECRET = '__CLEAR__';
  // Stands for a stored secret, which only the server knows.
  var MASKED_SECRET = '****';

  // Spaces are no secret, and would be stored in place of one.
  function emptyBlankSecrets() {
    settingsControls().forEach(function (el) {
      if (isSecret(el.id) && !el.value.trim()) el.value = '';
    });
  }

  // Asterisks alone, or the mask with something typed before or after it.
  function isMaskEdit(value) {
    return /^\*+$|^\*{4}|\*{4}$/.test(value.trim());
  }

  // Puts back each secret whose mask was edited, and says so: what is stored cannot be had back once replaced.
  function putBackMasks() {
    var back = {};
    var onlyAsterisks = {};
    liveControls().forEach(function (el) {
      if (!isSecret(el.id) || el.value === saved.values[el.id] || !isMaskEdit(el.value)) return;
      back[el.id] = saved.values[el.id];
      onlyAsterisks[el.id] = /^\*+$/.test(el.value.trim());
    });
    var keys = Object.keys(back);
    if (!keys.length) return false;
    put(back);
    var untouched = keys.filter(function (key) { return onlyAsterisks[key] && saved.values[key]; });
    var refused = keys.filter(function (key) { return untouched.indexOf(key) === -1; });
    var said = [];
    if (untouched.length) {
      said.push('Nothing new was entered for ' + inWords(untouched.map(fieldLabel)) + ', so ' +
        (untouched.length > 1 ? 'they stay as they were.' : 'it stays as it was.'));
    }
    if (refused.length) {
      said.push('A secret can’t start or end with ****. ' + inWords(refused.map(fieldLabel)) +
        (refused.length > 1 ? ' stay as they were.' : ' stays as it was.'));
    }
    window.UIFeedback.toast(said.join(' '), { duration: 8000 });
    return true;
  }

  // A secret once stored is the server's alone: the page holds the mask for it.
  function asStored(values) {
    var out = Object.assign({}, values);
    Object.keys(out).forEach(function (key) {
      if (isSecret(key) && out[key] !== '') out[key] = MASKED_SECRET;
    });
    return out;
  }

  function clearedSecrets(sent) {
    return changedKeys(saved, sent).filter(function (key) { return isSecret(key) && sent.values[key] === ''; });
  }

  function confirmClear(keys) {
    var many = keys.length > 1;
    var labels = keys.map(fieldLabel);
    return window.UIFeedback.confirm({
      title: many ? 'Remove ' + keys.length + ' saved secrets?' : 'Remove the saved ' + labels[0] + '?',
      body: many
        ? 'mediaman will delete the saved ' + inWords(labels) + '. What uses them stops working until you enter them again.'
        : 'mediaman deletes what it has stored, and what uses it stops working until you enter it again.',
      confirmLabel: 'Remove and save',
      confirmVariant: 'danger',
      cancelLabel: many ? 'Keep them' : 'Keep it',
    });
  }

  function thingLabel(key) {
    var part = /^(lib|path):(.*)$/.exec(key);
    if (!part) return fieldLabel(key);
    var title = MM.settings.diskThresholds.titleOf(part[2]);
    return part[1] === 'lib' ? 'whether ' + title + ' is looked after' : 'folder of ' + title;
  }

  function leftAsStored(keys) {
    var names = inWords(keys.map(thingLabel));
    return names.charAt(0).toUpperCase() + names.slice(1) +
      (keys.length > 1 ? ' were left as they were stored.' : ' was left as it was stored.');
  }

  function askToCheck(keys) {
    if (!keys.length) return;
    window.UIFeedback.toast(
      'Shown as mediaman has them now. Check: ' + keys.map(thingLabel).join(', ') + '.',
      { duration: 8000 }
    );
  }

  // A value as its control would hold it.
  function asHeld(el, value) {
    var was = valueOf(el);
    el.value = value;
    var held = valueOf(el);
    el.value = was;
    return held;
  }

  // What is stored, from the server's settings: every library, and the settings not known for sure.
  function storedFrom(data) {
    var values = Object.assign({}, saved.values);
    Object.keys(unsure).forEach(function (key) {
      if (!(key in values)) return;
      if (key in data) values[key] = asHeld(document.getElementById(key), String(data[key]));
      else if (isSecret(key)) values[key] = '';
    });
    return { values: values, disk: saved.disk && MM.settings.diskThresholds.fromServer(data) };
  }

  // Of the things not known for sure, those whose value a person who put them back would not expect.
  function unexpected(stored, keys) {
    var has = things(stored);
    return keys.filter(function (key) {
      return has[key] !== unsure[key].old || (isSecret(key) && has[key] !== '');
    });
  }

  // What to send of `now` once the server has told what is stored: a thing put back is sent only
  // where a save with no answer did change it and the undo lets no more be deleted. Otherwise it
  // is taken from the server, where another page may have set it since; `kept` are those that were.
  function settle(now, data) {
    var stored = storedFrom(data);
    var was = things(saved);
    var mine = things(now);
    var has = things(stored);
    function putBack(key) { return !!unsure[key] && mine[key] === unsure[key].old; }
    function undone(key) {
      if (isSecret(key) && mine[key] === MASKED_SECRET) return false;
      return unsure[key].sent.indexOf(has[key]) !== -1 && !evictsMore(key, mine[key], has[key]);
    }
    var sent = rebase(now, stored, function (key) {
      if (putBack(key)) return undone(key);
      return !!unsure[key] || mine[key] !== was[key];
    });
    var notPutBack = unexpected(stored, Object.keys(unsure).filter(function (key) {
      return putBack(key) && !undone(key);
    }));
    saved = stored;
    var next = things(sent);
    Object.keys(unsure).forEach(function (key) { if (next[key] === has[key]) delete unsure[key]; });
    show(sent, now);
    return { sent: sent, kept: notPutBack };
  }

  // What is held for a provider not shown is put back only by `all`: Discard, which puts back everything.
  function put(values, all) {
    settingsControls().forEach(function (el) {
      if (!(el.id in values) || valueOf(el) === values[el.id] || (!all && isHeld(el))) return;
      if (el.type === 'checkbox' || el.type === 'radio') el.checked = values[el.id];
      else el.value = values[el.id];
    });
    if (MM.settings.toggles && MM.settings.toggles.sync) MM.settings.toggles.sync();
    if (MM.settings.integrations && MM.settings.integrations.showMailProvider) MM.settings.integrations.showMailProvider();
    if (MM.settings.ai) MM.settings.ai.sync(!!all);
    if (MM.settings.aiOptions) MM.settings.aiOptions.sync();
  }

  function restoreSaved() {
    if (!saved) return;
    put(saved.values, true);
    if (saved.disk && MM.settings.diskThresholds) MM.settings.diskThresholds.restore(saved.disk);
    paintTests();
  }

  // What to do about one field, matched on what the server says of it; the field's
  // name from the page goes in front, and {unit} is the one that name ends in.
  var FIELD_ERROR_WORDS = [
    [/scheme must be http or https/i, 'enter an address that starts with http:// or https://.'],
    [/must include a host/i, 'add a server name after http:// or https://.'],
    [/invalid URL/i, 'enter a valid address.'],
    [/must not exceed|at most \d+ characters|too long/i, 'this is too long.'],
    [/start or end with \*{4}/, 'it can’t start or end with ****.'],
    [/CR, LF, or NUL|ASCII printable/i, 'remove the characters that are not allowed.'],
    [/must be between (\d+) and (\d+)( \w+)?/i, 'enter a number from $1 to $2$3.'],
    [/must be at least (\d+)( \w+)?/i, 'enter at least $1$2.'],
    [/must be at most (\d+)( \w+)?/i, 'enter at most $1$2.'],
    [/integer/i, 'enter a whole number{unit}.'],
    [/timezone/i, 'choose a time zone mediaman knows.'],
    [/must be one of/i, 'choose one of the options offered.'],
    [/must be a number from (\d+) to (\d+)/i, 'enter a number from $1 to $2.'],
    [/must be an AWS region, such as ([\w-]+)/i, 'enter an AWS region, such as $1.'],
    [/host name or an IP address/i, 'enter a host name or an IP address.'],
    [/must be an email address/i, 'enter an email address.'],
    [/must be capital letters and digits/i, 'use capital letters and digits only.'],
    [/must be ASCII letters, digits and symbols/i, 'use plain letters, digits and symbols only.'],
  ];

  function inWords(names) {
    return names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
  }

  // The label a person sees for a setting, or its key in words when the page has none.
  function fieldLabel(key) {
    var el = document.getElementById(key);
    var label = el && el.getAttribute('aria-label');
    if (label) return label;
    var words = key.replace(/_/g, ' ');
    return words.charAt(0).toUpperCase() + words.slice(1);
  }

  function fieldError(key, msg) {
    // "Keep free on each disk, in GB": the unit is said with the number, not the name.
    var named = /^(.*?)(?:,? in (\w+))?$/.exec(fieldLabel(key));
    var label = named[1], unit = named[2];
    for (var i = 0; i < FIELD_ERROR_WORDS.length; i++) {
      var m = msg.match(FIELD_ERROR_WORDS[i][0]);
      if (m) {
        var words = FIELD_ERROR_WORDS[i][1]
          .replace('{unit}', unit ? ' of ' + unit : '')
          .replace(/\$(\d)/g, function (_, n) { return m[n] || ''; });
        if (unit) words = words.replace(/(\d)\.$/, '$1 ' + unit + '.');
        return label + ': ' + words;
      }
    }
    return label + ': that value can’t be saved.';
  }

  var NO_ADMIN = 'You no longer have admin access. Reload the page.';

  var URL_REFUSALS = ['ssrf_blocked', 'invalid_url', 'url_too_long'];

  // The keys of `payload` a refusal of addresses names, or none when it is no such refusal or
  // nothing else would be left to save.
  function refusedAddresses(err, payload) {
    var data = err && err.status === 400 && err.data;
    if (!data || URL_REFUSALS.indexOf(data.error) === -1 || !Array.isArray(data.detail)) return [];
    var keys = data.detail.map(function (d) { return Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : null; })
      .filter(function (key) { return typeof key === 'string' && key in payload; });
    var rest = Object.keys(payload).filter(function (key) { return keys.indexOf(key) === -1 && key !== 'plex_libraries_base'; });
    return rest.length ? keys : [];
  }

  // Turn FastAPI 422 bodies into a one-line human summary.
  function summariseSaveError(data, statusCode) {
    // A 403 left over once the password re-check has had its turn: this account is no admin now.
    if (statusCode === 403 && !(data && data.reauth_required)) {
      return (data && data.detail === 'password_change_required' && data.message) || NO_ADMIN;
    }
    if (data && Array.isArray(data.detail) && data.detail.length) {
      return data.detail.map(function (d) {
        var loc = Array.isArray(d.loc) ? d.loc.filter(function (p) { return p !== 'body'; }) : [];
        if (!loc.length || typeof loc[0] !== 'string') return 'Save failed — try again.';
        return d.text || fieldError(loc[0], String(d.msg || ''));
      }).filter(function (line, i, all) { return all.indexOf(line) === i; }).join(' ');
    }
    if (data && typeof data.detail === 'string') return data.detail;
    if (data && data.message) return data.message;
    // A proxy's 429 comes with no words of ours.
    if (statusCode === 429) return 'That’s a lot at once. Wait a minute, then try again.';
    return 'Save failed — try again.';
  }

  // The fields a save was refused for, each with its reason beside it, as [field, reason].
  var marked = [];

  // A field refused in a part of the page not on show is brought into view first.
  function showHidden(detail) {
    (Array.isArray(detail) ? detail : []).forEach(function (d) {
      var loc = Array.isArray(d.loc) ? d.loc.filter(function (p) { return p !== 'body'; }) : [];
      var field = typeof loc[0] === 'string' && document.getElementById(loc[0]);
      if (field && MM.settings.integrations && MM.settings.integrations.showField) MM.settings.integrations.showField(field);
    });
  }

  // A reason goes at the foot of the field's row, or else after the box the field sits in.
  function placeReason(field, reason) {
    var row = field.closest('.setg-row');
    if (row) { row.appendChild(reason); return; }
    var box = field.closest('.thresh-field, .inp-wrap') || field;
    box.parentNode.insertBefore(reason, box.nextSibling);
  }

  function unmark(field) {
    marked = marked.filter(function (pair) {
      if (field && pair[0] !== field) return true;
      pair[0].removeAttribute('aria-invalid');
      var described = (pair[0].getAttribute('aria-describedby') || '').split(' ').filter(function (id) {
        return id && id !== pair[1].id;
      });
      if (described.length) pair[0].setAttribute('aria-describedby', described.join(' '));
      else pair[0].removeAttribute('aria-describedby');
      pair[1].remove();
      return false;
    });
  }

  // Each refused field the page shows, marked invalid with its reason beside it; returns them in order.
  function markRefused(detail) {
    unmark();
    var fields = [];
    (Array.isArray(detail) ? detail : []).forEach(function (d) {
      var loc = Array.isArray(d.loc) ? d.loc.filter(function (p) { return p !== 'body'; }) : [];
      var field = typeof loc[0] === 'string' && document.getElementById(loc[0]);
      if (!field || fields.indexOf(field) !== -1) return;
      fields.push(field);
      var reason = document.createElement('div');
      reason.className = 'fld-sub is-err setg-refused';
      reason.id = field.id + '-refused';
      reason.textContent = d.text || fieldError(loc[0], String(d.msg || ''));
      placeReason(field, reason);
      field.setAttribute('aria-invalid', 'true');
      var described = field.getAttribute('aria-describedby');
      field.setAttribute('aria-describedby', (described ? described + ' ' : '') + reason.id);
      marked.push([field, reason]);
    });
    return fields;
  }

  // Number fields whose value is outside the min and max the page gives them, as a refusal's detail.
  function outOfRange() {
    return liveControls().filter(function (el) { return el.type === 'number' && el.value !== '' && !el.disabled; })
      .map(function (el) {
        var n = Number(el.value);
        var min = el.getAttribute('min');
        var max = el.getAttribute('max');
        var low = min !== null && min !== '' && !(n >= Number(min));
        var high = max !== null && max !== '' && !(n <= Number(max));
        if (!low && !high) return null;
        // "Keep free on each disk, in GB" gives the unit the reason ends in.
        var unit = /\sin (\w+)$/.exec(fieldLabel(el.id));
        var range = min !== null && max !== null ? 'must be between ' + min + ' and ' + max
          : low ? 'must be at least ' + min : 'must be at most ' + max;
        // A field may give its own words for this.
        var say = el.getAttribute('data-say-range');
        return { loc: ['body', el.id], msg: range + (unit ? ' ' + unit[1] : ''), text: say };
      }).filter(Boolean);
  }

  var PERSON_MOVES = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  var stopKeepingClear = function () {};

  // Every field a save was refused for is marked; the first is brought out from under the bar and focused.
  function showRefused(data) {
    stopKeepingClear();
    var field = markRefused(data && data.detail)[0];
    if (!field) return false;
    field.focus({ preventScroll: true });
    // The row holds the reason too, which sits under the field.
    var row = field.closest('.setg-row') || field.closest('.fld-row') || field;
    var scroller = row.closest('.stx__body') || window;
    // A section's own bar stands in this one's place, which then has no top to keep clear of.
    var over = document.querySelector('.stx-save--own:not([hidden])') || savebar;
    if (!over || !window.ResizeObserver) { row.scrollIntoView({ block: 'nearest' }); return true; }
    // The bar takes a frame or more to settle around the error, and the page's room for it lags behind,
    // so the row follows the bar's real top until the person moves on their own.
    var shown = false;
    var observer = new ResizeObserver(function () {
      if (!shown) { row.scrollIntoView({ block: 'nearest' }); shown = true; }
      var under = row.getBoundingClientRect().bottom - over.getBoundingClientRect().top + 11;
      if (under > 0) scroller.scrollBy(0, under);
    });
    function stop() {
      observer.disconnect();
      PERSON_MOVES.forEach(function (t) { document.removeEventListener(t, stop, true); });
      stopKeepingClear = function () {};
    }
    PERSON_MOVES.forEach(function (t) { document.addEventListener(t, stop, true); });
    stopKeepingClear = stop;
    observer.observe(over, { box: 'border-box' });
    return true;
  }

  function isDirty() { return !!savebar && savebar.classList.contains('on'); }

  function init(opts) {
    var getPayload = (opts && opts.getPayload) || function () { return {}; };
    var refreshOverviewHero = (opts && opts.refreshOverviewHero) || function () {};

    savebar = document.getElementById('setg-savebar');
    if (savebar) savebar.addEventListener('animationend', function (e) {
      if (e.target === savebar && !savebar.classList.contains('on')) endLeaving();
    });
    document.addEventListener('mm:you-shown', tellPage);
    document.addEventListener('mm:you-hidden', tellPage);
    if (savebar && window.MutationObserver) {
      new window.MutationObserver(easeHeight).observe(savebar, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }
    if (savebar && window.ResizeObserver) {
      var resized = new window.ResizeObserver(tellPage);
      resized.observe(savebar);
      Array.prototype.forEach.call(document.querySelectorAll('.stx-save--own'), function (b) { resized.observe(b); });
    }
    // An expired session must not redirect away from edits that are not saved, here or
    // elsewhere on the page; a second start takes the place of the first, not wraps it.
    var before = MM.api.hasUnsavedChanges || function () { return false; };
    if (before.settingsBefore) before = before.settingsBefore;
    var unsaved = function () {
      var other = before();
      var own = [MM.settings.files, MM.settings.downloading];
      return isDirty() || own.some(function (s) { return !!s && s.isDirty(); }) || other;
    };
    unsaved.settingsBefore = before;
    MM.api.hasUnsavedChanges = unsaved;
    var saveBtn   = document.getElementById('btn-save');
    var discardBtn = document.getElementById('btn-discard');
    var statusEl  = document.getElementById('save-status');
    var msgEl = savebar && savebar.querySelector('.sb-msg');
    var SAVE_LABEL = 'Save Settings';
    var UNSAVED_TEXT = 'Unsaved changes';
    var STANDING_TEXT = 'Edits apply to every section at once.';
    function unsavedKeys() {
      return saved ? changedKeys(saved, snapshot()).concat(Object.keys(unsure)) : [];
    }
    function sectionsOf(keys) {
      var names = [];
      keys.forEach(function (key) {
        var el = /^(plex_libraries|disk_thresholds|lib:|path:)/.test(key)
          ? document.querySelector('.stx-sec[data-sec="libraries"]')
          : document.getElementById(key);
        var sec = el && el.closest('.stx-sec');
        var name = sec && sec.getAttribute('data-title');
        if (name && names.indexOf(name) === -1) names.push(name);
      });
      return names;
    }
    // The sections holding what is not saved, as "In Libraries, Connections".
    function standing() {
      var names = sectionsOf(unsavedKeys());
      return names.length ? 'In ' + names.join(', ') : STANDING_TEXT;
    }
    // Never empty while anything is unsaved: another section's Save goes by it.
    unsavedNames = function () {
      var keys = unsavedKeys();
      var names = sectionsOf(keys);
      return keys.length && !names.length ? ['Settings'] : names;
    };
    var UNSURE_TEXT = 'The last save may have been stored. Save again to be sure.';

    function edited(e) {
      if (!shown() || !isSettingsInput(e.target)) return;
      lastEdited = e.target;
      if (e.target.getAttribute('aria-invalid') === 'true') unmark(e.target);
      markDirty();
    }
    document.addEventListener('input', edited, true);
    document.addEventListener('change', edited, true);


    function setSaveError(msg) {
      if (savebar) savebar.classList.add('is-error');
      if (statusEl) statusEl.textContent = msg;
      if (saveBtn) {
        saveBtn.classList.remove('btn--primary');
        saveBtn.classList.add('btn--danger');
        saveBtn.textContent = 'Try again';
      }
    }

    // A refusal of fields is mended in the fields: Save, not Try again, until they are edited.
    function refuse(msg, data) {
      // Brought up first: showing it is an edit, which would take the reason off the bar again.
      showHidden(data && data.detail);
      setSaveError(msg);
      if (!showRefused(data) || !saveBtn) return;
      saveBtn.classList.remove('btn--danger');
      saveBtn.classList.add('btn--primary');
      saveBtn.textContent = SAVE_LABEL;
    }

    function clearSaveError() {
      stopKeepingClear();
      if (savebar) savebar.classList.remove('is-error', 'is-partial');
      if (saveBtn) {
        saveBtn.classList.remove('btn--danger');
        saveBtn.classList.add('btn--primary');
        saveBtn.textContent = SAVE_LABEL;
      }
      if (statusEl) statusEl.textContent = standing();
    }

    // The success state, until its timers have run or an edit ends it early.
    var successTimers = [];
    // What the bar says was left as it was stored, for a toast where an edit takes those words away.
    var leftOut = [];
    function tellLeftOut() {
      askToCheck(leftOut);
      leftOut = [];
    }
    function endSuccess() {
      if (!successTimers.length) return;
      successTimers.forEach(clearTimeout);
      successTimers = [];
      saveBtn.textContent = SAVE_LABEL;
      saveBtn.disabled = false;
      if (discardBtn) discardBtn.disabled = false;
      if (msgEl) msgEl.textContent = UNSAVED_TEXT;
      savebar.classList.remove('is-saved', 'is-partial');
    }
    // The bar shows while anything differs from what was saved. A save under way keeps it and its words.
    var saving = false;
    var underWay = null; // the save or discard the server is being asked about, as a Promise
    var dropped = null; // the page as it was when the save out now was discarded

    function answer(ok, message) { return { ok: ok, message: message || '' }; }
    function answered(ok, message) { return Promise.resolve(answer(ok, message)); }
    onEdit = function () {
      if (!savebar || saving) return;
      if (savebar.classList.contains('is-error')) clearSaveError();
      var clean = !isUnsure() && !changedKeys(saved, snapshot()).length;
      if (clean) recheck([]);
      // After a save the bar goes by itself.
      if (clean && successTimers.length) return;
      if (successTimers.length || clean) {
        endSuccess();
        savebar.classList.remove('is-partial');
        if (statusEl) statusEl.textContent = standing();
        tellLeftOut();
      }
      showBar(!clean);
      if (isUnsure() && statusEl && statusEl.textContent !== UNSURE_TEXT) {
        savebar.classList.add('is-partial');
        statusEl.textContent = UNSURE_TEXT;
      } else if (!clean && statusEl && !isUnsure() && !savebar.classList.contains('is-partial')) {
        statusEl.textContent = standing();
      }
    };

    // The button is the way back in, so give it focus again.
    function reenable(hadFocus) {
      saveBtn.disabled = false;
      if (discardBtn) discardBtn.disabled = false;
      if (hadFocus && focusLost()) saveBtn.focus({ preventScroll: true });
    }

    // Nothing in the bar answers while the server is asked. Returns whether the focus was in it,
    // since disabling its buttons takes the focus away.
    function startAsking() {
      var hadFocus = savebar && savebar.contains(document.activeElement);
      unmark();
      saving = true;
      leftOut = [];
      saveBtn.disabled = true;
      // Discard would put back values the server no longer holds.
      if (discardBtn) discardBtn.disabled = true;
      clearSaveError();
      return hadFocus;
    }

    // What a save with no answer stored is known only to the server.
    function askStored(hadFocus, not, then) {
      return MM.api.get('/api/settings').then(then, function () {
        var words = 'Couldn’t check what the last save stored, so nothing was ' + not + '.';
        saving = false;
        setSaveError(words);
        // Try again would save what was to be discarded.
        if (not === 'discarded') saveBtn.textContent = SAVE_LABEL;
        reenable(hadFocus);
        return answer(false, words);
      });
    }

    // A field the page marks required, emptied since it was saved: the server would keep what it has and
    // say it saved. One whose stored value it could not show is left alone.
    function emptiedRequired() {
      return liveControls().filter(function (el) {
        return el.getAttribute('required') !== null && valueOf(el) === '' && saved.values[el.id] !== '';
      });
    }

    function runSave(fromKeyboard) {
      dropped = null;
      underWay = startSave(fromKeyboard).then(function (result) {
        if (!dropped) return result;
        return putBackDropped().then(function () { return result; });
      });
      return underWay;
    }

    // Ends a save that was discarded while it was out: the fields go to what the server holds.
    function putBackDropped() {
      if (isUnsure()) return discardUnsure(false);
      if (!changedKeys(saved, snapshot()).length) return Promise.resolve();
      // What was edited since the Discard stays.
      if (!changedKeys(dropped, snapshot()).length) putBackSaved(false);
      else {
        unmark();
        clearSaveError();
        show(saved, dropped);
        markDirty();
      }
      return Promise.resolve();
    }

    function startSave(fromKeyboard) {
      if (!saveBtn) return answered(false);
      var emptied = emptiedRequired();
      if (emptied.length) {
        var needed = inWords(emptied.map(function (el) { return fieldLabel(el.id); })) + ' can’t be left empty.';
        refuse(needed, {
          detail: emptied.map(function (el) {
            return { loc: ['body', el.id], text: fieldLabel(el.id) + ' can’t be left empty.' };
          }),
        });
        return answered(false, needed);
      }
      var outside = outOfRange();
      if (outside.length) {
        var range = summariseSaveError({ detail: outside }, 422);
        refuse(range, { detail: outside });
        return answered(false, range);
      }
      if (putBackMasks()) {
        markDirty();
        if (!savebar.classList.contains('on')) { settleAfterHide(fromKeyboard); return Promise.resolve({ ok: true, message: '', nothing: true }); }
      }
      var hadFocus = startAsking();
      saveBtn.textContent = 'Saving…';
      emptyBlankSecrets();
      var now = snapshot();
      if (!isUnsure()) return send(now, fromKeyboard, hadFocus, false, []);
      return askStored(hadFocus, 'saved', function (data) {
        var settled = settle(now, data);
        return send(settled.sent, fromKeyboard, hadFocus, !changedKeys(saved, settled.sent).length, settled.kept);
      });
    }

    function send(sent, fromKeyboard, hadFocus, done, kept) {
      if (dropped) {
        saving = false;
        reenable(hadFocus);
        // Nothing may be left to put back, so the bar is settled here.
        clearSaveError();
        markDirty();
        return answer(false);
      }
      var cleared = clearedSecrets(sent);
      if (!cleared.length) return deliver(sent, fromKeyboard, hadFocus, done, kept);
      saveBtn.textContent = SAVE_LABEL;
      // The dialog gives the focus back to what has it now.
      reenable(hadFocus);
      return confirmClear(cleared).then(function (ok) {
        if (ok) {
          startAsking();
          saveBtn.textContent = 'Saving…';
          return deliver(sent, fromKeyboard, hadFocus, done, kept);
        }
        saving = false;
        var back = {};
        cleared.forEach(function (key) {
          back[key] = saved.values[key];
          // The server has just shown it is still there, so a lost removal of it was not made.
          if (unsure[key] && unsure[key].sent.every(function (value) { return value === ''; })) delete unsure[key];
        });
        put(back);
        askToCheck(kept);
        markDirty();
        if (!savebar.classList.contains('on')) settleAfterHide(fromKeyboard);
        return answer(false);
      });
    }

    // While the password is asked for, the bar says so rather than that it is saving.
    function putSettings(payload) {
      // Asked before each PUT: the password box and a refused address both put off a send.
      if (dropped) return Promise.reject({ error: 'discarded' });
      saveBtn.textContent = 'Saving…';
      return MM.api.put('/api/settings', payload).catch(function (err) {
        if (err && err.status === 403 && err.data && err.data.reauth_required) {
          saveBtn.textContent = SAVE_LABEL;
          if (statusEl) statusEl.textContent = 'Confirm it’s you to save.';
        }
        throw err;
      });
    }

    // Routes through MM.reauth.run() so CSRF headers, credentials, and the reauth-modal
    // flow are applied consistently. With `done` the server has it all; of `kept`, which the person
    // put back, it has what it had.
    function deliver(sent, fromKeyboard, hadFocus, done, kept) {
      // Only what was changed is sent: the rest may be a default nobody chose, or older than what another tab saved.
      var all = getPayload(sent, saved);
      var payload = {};
      changedKeys(saved, sent).forEach(function (key) { if (key in all) payload[key] = all[key]; });
      clearedSecrets(sent).forEach(function (key) { payload[key] = CLEAR_SECRET; });
      if ('plex_libraries' in payload) payload.plex_libraries_base = saved.disk.libs;

      // The server stores all or nothing, so addresses it refuses are left out and the rest sent again.
      var refusal = null;
      var refusedKeys = [];
      // What a save can have stored: the sent values, but the refused addresses as they were saved before.
      function storable() {
        var values = Object.assign({}, sent.values);
        refusedKeys.forEach(function (key) { values[key] = saved.values[key]; });
        return { values: values, disk: sent.disk };
      }
      return (done ? Promise.resolve({ status: 'saved' }) : MM.reauth.run(function () {
        return putSettings(payload).catch(function (err) {
          var keys = refusedAddresses(err, payload);
          if (!keys.length) throw err;
          refusal = err.data;
          refusedKeys = refusedKeys.concat(keys);
          payload = Object.assign({}, payload);
          keys.forEach(function (key) { delete payload[key]; });
          return putSettings(payload);
        });
      }, { what: 'save these settings' }))
        .then(function (data) {
          saving = false;
          var ignored = (data.ignored || []).filter(function (k) { return k !== 'status'; });

          unsure = {};
          var stored = storable();
          // A save may store more than this page sent, such as another page's choices.
          var merged = sent.disk && 'plex_libraries' in data;
          saved = { values: asStored(stored.values), disk: merged ? MM.settings.diskThresholds.fromServer(data) : sent.disk };
          show(saved, stored);
          recheck(Object.keys(payload));
          if (('plex_url' in payload || 'plex_token' in payload) && MM.settings.diskThresholds) MM.settings.diskThresholds.loadLibraries();
          if (MM.settings.newsletter && MM.settings.newsletter.settingsSaved) MM.settings.newsletter.settingsSaved();
          refreshOverviewHero();
          var page = snapshot();
          var edited = changedKeys(saved, page).some(function (key) {
            return refusedKeys.indexOf(key) === -1 || page.values[key] !== sent.values[key];
          });
          var partial = edited || kept.length > 0 || refusedKeys.length > 0;
          var except = refusedKeys.map(fieldLabel).concat(edited ? ['what you changed since'] : []);
          // Brought up first: showing it is an edit, which would take the reason off the bar again.
          if (refusal) showHidden(refusal.detail);
          saveBtn.textContent = partial ? SAVE_LABEL : 'Saved ✓';
          savebar.classList.add(partial ? 'is-partial' : 'is-saved');
          var words = partial
            ? (except.length ? 'Saved, except ' + inWords(except) + '.' : 'Saved.') + (kept.length ? ' ' + leftAsStored(kept) : '')
            : ignored.length ? 'Saved · ignored unknown: ' + ignored.join(', ') : 'Settings saved';
          if (statusEl) statusEl.textContent = words;
          var result = refusedKeys.length
            ? { ok: false, message: words, partly: true }
            : answer(true, kept.length ? leftAsStored(kept) : '');
          result.sent = Object.keys(payload).filter(function (key) { return key !== 'plex_libraries_base'; });
          result.sections = sectionsOf(result.sent);
          leftOut = kept;
          if (refusal) showRefused(refusal);
          if (edited || refusedKeys.length) {
            showBar(true);
            reenable(hadFocus);
            return result;
          }
          if (msgEl) msgEl.textContent = 'No unsaved changes';
          giveFocusBack(fromKeyboard);
          // What was left out takes as long to read as a toast that names it.
          var hideAfter = kept.length ? 8000 : 600;
          successTimers = [
            setTimeout(function () { leftOut = []; markClean(); }, hideAfter),
            setTimeout(function () {
              endSuccess();
              if (statusEl && !ignored.length) statusEl.textContent = standing();
            }, hideAfter + 1600),
          ];
          return result;
        })
        .catch(function (err) {
          saving = false;
          askToCheck(kept);
          if (err && err.error === 'discarded') {
            reenable(hadFocus);
            return answer(false);
          }
          // MM.reauth.run() rejects with 'reauth_cancelled' when the user
          // dismisses the modal — show a polite message rather than a server
          // error. All other rejections are APIError instances from MM.api.
          if (err && err.error === 'reauth_cancelled') {
            setSaveError('Not saved. Confirm it’s you to save.');
            reenable(hadFocus);
            return answer(false);
          }
          // With no answer, or the server's own failure, the settings may be stored all the same.
          if (!err || !err.status || err.status >= 500) {
            unchecked = unchecked.concat(Object.keys(payload));
            rememberUnsure(storable());
          }
          var why;
          if (err && err.status) {
            // Reconstruct a minimal data envelope so summariseSaveError can
            // read detail / error fields that MM.api.APIError already parsed.
            why = summariseSaveError(err.data || {}, err.status);
            refuse(why, err.data);
          } else {
            // Status 0 is a request with no answer; its message is the
            // shared network wording.
            why = MM.api.messageOf(err, 'Save failed — try again.');
            setSaveError(why);
          }
          reenable(hadFocus);
          var result = answer(false, why);
          result.unsure = !err || !err.status || err.status >= 500;
          return result;
        });
    }

    if (saveBtn) saveBtn.addEventListener('click', function (e) {
      // A click from Enter or Space on the button has detail 0; a pointer click has 1 or more.
      runSave(e.detail === 0);
    });

    saved = snapshot(servedValue);
    // Chrome puts back what was typed only once the page has loaded.
    window.addEventListener('pageshow', function () { if (shown()) onEdit(); });

    function putBackSaved(fromKeyboard) {
      leftOut = [];
      unmark();
      restoreSaved();
      clearSaveError();
      refreshOverviewHero();
      settleAfterHide(fromKeyboard);
      recheck([]);
    }

    function discardUnsure(fromKeyboard) {
      var hadFocus = startAsking();
      underWay = askStored(hadFocus, 'discarded', function (data) {
        saving = false;
        saveBtn.disabled = false;
        discardBtn.disabled = false;
        saved = storedFrom(data);
        askToCheck(unexpected(saved, Object.keys(unsure)));
        unsure = {};
        putBackSaved(fromKeyboard);
        return answer(true);
      });
      return underWay;
    }

    saveNow = function (fromKeyboard) {
      if (saving) return underWay;
      return unsavedKeys().length ? runSave(fromKeyboard) : answered(true);
    };

    // The pane's own question has been asked before this is called. What is being sent can't be recalled.
    discardNow = function () {
      if (saving) {
        dropped = snapshot();
        return answered(false);
      }
      if (isUnsure()) return discardUnsure(false);
      putBackSaved(false);
      return answered(true);
    };

    if (discardBtn) discardBtn.addEventListener('click', function (e) {
      var fromKeyboard = e.detail === 0;
      // Safari gives a pressed button no focus, and the dialog hands the focus back to what had it.
      if (document.activeElement !== discardBtn) discardBtn.focus({ preventScroll: true });
      window.UIFeedback.confirm({
        title: 'Discard unsaved changes?',
        body: 'Every setting goes back to how it was last saved.',
        confirmLabel: 'Discard',
        confirmVariant: 'danger',
      }).then(function (ok) {
        if (!ok) return;
        if (isUnsure()) discardUnsure(fromKeyboard); else putBackSaved(fromKeyboard);
      });
    });
  }

  MM.settings.savebar = {
    init: init,
    markDirty: markDirty,
    isEdited: isEdited,
    isDirty: isDirty,
    tellPage: tellPage,
    savedValue: function (key) { return saved ? saved.values[key] : undefined; },
    discardNow: function () { return discardNow(); },
    save: function (fromKeyboard) { return saveNow(fromKeyboard); },
    names: function () { return unsavedNames(); },
  };
})();
