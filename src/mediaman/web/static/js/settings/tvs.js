/**
 * settings/tvs.js — the TVs & Casting section: every paired TV.
 *
 * What a TV says of itself is untrusted: it is only ever set as text.
 *
 * Cross-module dependencies:
 *   MM.api, MM.dom.icon, MM.dom.avatar, MM.settings.rows, window.UIFeedback
 *
 * Exposes:
 *   MM.settings.tvs.init()
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var wrap;

  var el = window.MM.dom.el;

  function button(text, kind, press) {
    var b = el('button', 'btn btn--' + kind + ' btn--sm', text);
    b.type = 'button';
    b.addEventListener('click', press);
    return b;
  }

  // An icon, its words in its tooltip.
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

  function when(iso) {
    var at = new Date(iso);
    if (isNaN(at)) return '';
    var time = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    var days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(at).setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'today, ' + time;
    if (days < 7) return at.toLocaleDateString('en-GB', { weekday: 'long' }) + ', ' + time;
    return at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long' });
  }

  function seen(tv) {
    if (tv.on) return 'On now';
    return tv.last_seen_at ? 'Off, last seen ' + when(tv.last_seen_at) : 'Off, not seen yet';
  }

  // How long ago, short enough to sit after the dot.
  function ago(iso) {
    var at = new Date(iso);
    if (isNaN(at)) return '';
    var mins = Math.floor((new Date() - at) / 6e4);
    var hours = Math.floor(mins / 60);
    var days = Math.floor(hours / 24);
    if (mins < 1) return 'seen just now';
    if (mins < 60) return 'seen ' + mins + ' min ago';
    if (hours < 24) return 'seen ' + hours + (hours === 1 ? ' hour' : ' hours') + ' ago';
    if (days < 2) return 'seen a day ago';
    if (days < 30) return 'seen ' + days + ' days ago';
    return 'seen ' + at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long' });
  }

  function onDot(tv) {
    var dot = el('span', 'conn-dot ' + (tv.on ? 'ok' : 'off'));
    dot.setAttribute('role', 'img');
    dot.setAttribute('aria-label', seen(tv));
    dot.setAttribute('title', seen(tv));
    return dot;
  }

  function urlOf(tv) { return '/api/tvs/' + tv.id; }

  // Fades a part out, then calls `gone`, unless `come` had it back first.
  function go(node, gone) {
    if (node.classList.contains('is-leaving')) return;
    node.inert = true;
    node.classList.add('is-leaving');
    function ended(e) { if (e.target === node) finish(); }
    function finish() {
      node.removeEventListener('animationend', ended);
      if (!node.classList.contains('is-leaving') || node._going !== finish) return;
      come(node);
      gone();
    }
    node._going = finish;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { finish(); return; }
    node.addEventListener('animationend', ended);
    // animationend never fires for what is not drawn.
    setTimeout(finish, 400);
  }

  function come(node) {
    node.inert = false;
    node.classList.remove('is-leaving');
    node._going = null;
  }

  function nameField(value, label) {
    var input = el('input', 'inp');
    input.type = 'text';
    input.maxLength = 40;
    input.value = value;
    input.setAttribute('aria-label', label);
    input.autocomplete = 'off';
    return input;
  }

  // Only what a body holds is refused with details.
  function isNameRefused(err) { return !!err.data && Array.isArray(err.data.detail); }

  function nameError(err) {
    return isNameRefused(err)
      ? 'Type a name of 1 to 40 letters or numbers.'
      : MM.api.messageOf(err, 'Couldn’t save the name. Try again.');
  }

  /* ── the list ── */

  function load() {
    return MM.api.get('/api/tvs/all').then(function (got) {
      show(got.tvs);
    }, function () {
      wrap.replaceChildren(MM.settings.rows.note('Couldn’t load the TVs.', 'err', load));
    });
  }

  function show(tvs) {
    if (!tvs.length) { showEmpty(); return; }
    var ul = el('ul', 'tv-list');
    tvs.forEach(function (tv) { ul.appendChild(row(tv)); });
    wrap.replaceChildren(ul);
  }

  function showEmpty() {
    var box = el('div', 'tv-empty');
    box.appendChild(el('b', '', 'No TVs yet'));
    wrap.replaceChildren(box);
  }

  function row(tv) {
    var li = el('li', 'tv-li');
    var line = el('div', 'tv-in');
    var ico = el('span', 'tv-ico');
    ico.appendChild(MM.dom.icon('i-tv'));
    li.appendChild(line);

    var txt = el('div', 'tv-txt');
    var label = el('span', 'tv-lbl', tv.name);
    txt.appendChild(label);
    txt.appendChild(onDot(tv));
    if (!tv.on && tv.last_seen_at && ago(tv.last_seen_at)) {
      // The dot already names it for a screen reader.
      var lastSeen = el('span', 'tv-seen', ago(tv.last_seen_at));
      lastSeen.setAttribute('aria-hidden', 'true');
      txt.appendChild(lastSeen);
    }
    if (!tv.people || !tv.people.length) tv.people = [tv.owner];
    li.appendChild(people());

    // Each person it is paired with; while there are two or more, any of them can be unpaired alone.
    function people() {
      var ul = el('ul', 'tv-ppl');
      tv.people.forEach(function (who) {
        var chip = el('li');
        chip.appendChild(MM.dom.avatar(who, tv.avatars && tv.avatars[who]));
        chip.appendChild(el('span', '', who));
        if (tv.people.length < 2) { ul.appendChild(chip); return; }
        var x = el('button', 'tv-ppl__x');
        x.type = 'button';
        x.appendChild(MM.dom.icon('i-xmark'));
        x.setAttribute('aria-label', 'Unpair ' + who + ' from ' + tv.name);
        x.addEventListener('click', function () {
          if (x.disabled) return;
          x.disabled = true;
          MM.api.delete('/api/tvs/' + tv.id + '/people/' + encodeURIComponent(who)).catch(function (err) {
            // Unpaired already is what was asked for.
            if (err.error !== 'not_found') throw err;
          }).then(function () {
            var held = MM.dom.focusStillIn(ul);
            tv.people = tv.people.filter(function (p) { return p !== who; });
            MM.settings.rows.leave(chip);
            // The one person left is unpaired with the TV itself.
            if (tv.people.length < 2) ul.querySelectorAll('.tv-ppl__x').forEach(function (b) { if (b !== x) b.remove(); });
            if (held) li.querySelector('.tv-acts .btn--danger').focus({ preventScroll: true });
            window.UIFeedback.success(who + ' is unpaired from ' + tv.name + '.');
          }, function (err) {
            x.disabled = false;
            window.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t unpair ' + who + '. Try again.'));
          });
        });
        chip.appendChild(x);
        ul.appendChild(chip);
      });
      return ul;
    }

    var acts = el('div', 'tv-acts');
    var rename = iconButton('i-pencil', 'Rename', 'ghost', editName);
    var unpair = iconButton('i-link-slash', 'Unpair', 'danger', ask);
    acts.appendChild(rename);
    acts.appendChild(unpair);
    nameButtons();

    function nameButtons() {
      [rename, unpair].forEach(function (b) {
        b.setAttribute('aria-label', b.getAttribute('title') + ' ' + tv.name);
      });
    }

    function rest() { line.replaceChildren(ico, txt, acts); }
    rest();

    function clear(cls) {
      var old = li.querySelector(cls);
      if (old) old.remove();
    }

    function editName() {
      clear('.tv-sure');
      var box = el('div', 'tv-edit');
      var input = nameField(tv.name, 'TV name');
      var save = button('Save', 'primary', commit);
      var status = el('p', 'tv-err');
      status.setAttribute('role', 'alert');

      function done() {
        rest();
        rename.focus();
      }
      function commit() {
        if (isBusy(save)) return;
        var name = input.value.trim();
        if (name === tv.name) { done(); return; }
        setBusy(save, 'Saving…');
        MM.api.patch(urlOf(tv), { name: name }).then(function (got) {
          tv.name = got.tv.name;
          label.textContent = tv.name;
          nameButtons();
          if (box.parentNode) done();
        }, function (err) {
          setBusy(save, '');
          status.textContent = nameError(err);
          input.focus();
        });
      }
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); commit(); }
        if (e.key === 'Escape') { e.preventDefault(); done(); }
      });
      box.appendChild(input);
      box.appendChild(button('Cancel', 'ghost', done));
      box.appendChild(save);
      box.appendChild(status);
      line.replaceChildren(ico, box);
      input.focus();
      input.select();
    }

    function ask() {
      var shown = li.querySelector('.tv-sure');
      if (shown && !shown.classList.contains('is-leaving')) return;
      clear('.tv-sure');
      var sure = el('div', 'tv-sure');
      sure.setAttribute('role', 'alertdialog');
      sure.setAttribute('aria-label', 'Unpair ' + tv.name + '?');
      var words = el('p', '', 'Unpair ' + tv.name + '? It stops playing at once and is ' +
        (tv.people && tv.people.length > 1 ? 'unpaired for everyone: ' + tv.people.join(' and ') + '. ' : 'gone from everyone’s list. ') +
        'To use it again, pair it with a new code.');
      var yes = button('Unpair this TV', 'danger', remove);
      var no = button('Cancel', 'ghost', cancel);
      var status = el('p', 'tv-err');
      status.setAttribute('role', 'alert');
      var two = el('div');
      two.appendChild(no);
      two.appendChild(yes);
      sure.appendChild(words);
      sure.appendChild(two);
      sure.appendChild(status);

      function cancel() {
        go(sure, function () { sure.remove(); });
        unpair.focus();
      }
      function remove() {
        if (isBusy(yes)) return;
        setBusy(yes, 'Unpairing…');
        // An admin among those it is paired with unpairs it for all of them, not just themself.
        MM.api.delete(urlOf(tv) + (tv.people && tv.people.length > 1 ? '?everyone=1' : '')).catch(function (err) {
          // Gone already is what was asked for.
          if (err.error !== 'not_found') throw err;
        }).then(function () {
          if (MM.tvRemote) MM.tvRemote.drop(tv.id);
          MM.settings.rows.leave(li, {
            focusSelector: '.tv-acts .btn--danger',
            fallback: wrap,
            done: function () { if (!wrap.querySelector('.tv-li')) showEmpty(); },
          });
          window.UIFeedback.success(tv.name + ' is unpaired.');
        }, function (err) {
          setBusy(yes, '');
          status.textContent = MM.api.messageOf(err, 'Couldn’t unpair it. Try again.');
        });
      }
      sure.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') { e.preventDefault(); cancel(); }
      });
      li.appendChild(sure);
      no.focus();
    }

    return li;
  }

  function init() {
    wrap = document.getElementById('tv-list-wrap');
    if (!wrap) return;
    load();
    // The list is read again each time the section is opened: a TV paired since is in it.
    document.addEventListener('mm:you-shown', function (e) {
      var d = e.detail || {};
      if (d.group === 'settings' && d.view === 'settings/tvs') load();
    });
  }

  MM.settings.tvs = { init: init };
})();
