/**
 * panel/tvs.js — the TVs page: each TV as a screen with its name, who it is paired for and whether
 * it is playing, pairing a new one, and for an admin the Chromecast switch.
 *
 * What plays is never read: of each TV only whether something does is kept. What a TV says of
 * itself is untrusted, and is only ever set as text.
 *
 * Needs core/api.js, core/dom.js, core/reauth.js, panel/parts.js, panel/controls.js,
 * panel/save.js and panel/pair.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.panel = MM.panel || {};

  var LIT = 'mediaman'; // on the screen of every TV that is on
  var BAD_NAME = 'Type a name of 1 to 40 letters or numbers.';
  var CALLS_MS = 5000; // a TV just paired has called by now

  var root = document.querySelector('[data-you-group="tvs"]');
  var wall = root.querySelector('[data-tv-wall]');
  var pairing = root.querySelector('[data-tv-pair]');
  var admin = root.getAttribute('data-admin') === 'true';
  var me = root.getAttribute('data-user');
  var el = MM.dom.el;
  var tvs = null;
  var reads = 0; // a read begun before a change here is of the list before it

  /* ── The list ── */

  function kept(tv) {
    var people = tv.people && tv.people.length ? tv.people.slice() : [tv.owner || me];
    return {
      id: tv.id, name: tv.name, people: people, avatars: tv.avatars || {}, seen: tv.last_seen_at,
      on: !!tv.on, playing: admin ? !!tv.playing : !!tv.play,
    };
  }

  function fetch() {
    return MM.api.get(admin ? '/api/tvs/all' : '/api/tvs').then(function (got) { return got.tvs.map(kept); });
  }

  function load() {
    var mine = ++reads;
    fetch().then(function (got) {
      if (mine !== reads) return;
      tvs = got;
      draw();
    }, function () {
      // What is on show already stays.
      if (mine !== reads || tvs) return;
      wall.replaceChildren(MM.parts.note({ title: 'Couldn’t load the TVs.', action: { label: 'Try again', onPress: load } }));
    });
  }

  function find(id) { return (tvs || []).filter(function (t) { return t.id === id; })[0]; }

  function join(names) {
    return names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
  }

  function seen(iso) {
    var at = new Date(iso || NaN);
    if (isNaN(at)) return 'Not seen yet';
    var today = new Date(Date.now());
    var days = Math.round((new Date(today).setHours(0, 0, 0, 0) - new Date(at).setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'Seen today';
    if (days === 1) return 'Seen yesterday';
    var form = { day: 'numeric', month: 'long' };
    if (at.getFullYear() !== today.getFullYear()) form.year = 'numeric';
    return 'Seen ' + at.toLocaleDateString('en-GB', form);
  }

  function screen(on) {
    var word = on ? el('span', null, [LIT.slice(0, 5), el('i', null, LIT.slice(5))]) : null;
    return el('div', 'tv-set', el('div', 'tv-glass', word), { 'aria-hidden': 'true' });
  }

  function card(tv) {
    var on = tv.on || tv.playing;
    var name = el('button', 'gl-link tv-name', [el('span', null, tv.name), MM.dom.icon('i-chevron-down')], {
      type: 'button', 'aria-haspopup': 'menu', 'aria-label': tv.name + ', rename or unpair', 'data-tv': tv.id, 'data-changes': '',
    });
    name.addEventListener('click', function () {
      if (name.getAttribute('aria-disabled') !== 'true') options(name, tv);
    });
    var who = el('span', 'tv-who', tv.people.map(function (p) { return MM.dom.avatar(p, tv.avatars[p]); }),
      { role: 'img', 'aria-label': join(tv.people) });
    return el('div', 'tv-one' + (on ? ' is-on' : ''), [
      screen(on), name,
      el('small', null, tv.playing ? 'Playing' : tv.on ? 'On, nothing playing' : seen(tv.seen)),
      who,
    ]);
  }

  function nameButton(id) { return wall.querySelector('[data-tv="' + id + '"]'); }

  function draw() {
    var held = document.activeElement && wall.contains(document.activeElement) && document.activeElement.getAttribute('data-tv');
    wall.replaceChildren.apply(wall, tvs.length ? tvs.map(card) : [el('p', 'gl-note', 'No TVs yet.')]);
    var back = held && nameButton(held);
    if (back) back.focus({ preventScroll: true });
  }

  /* ── Names ── */

  function rename(id, name) {
    var tv = find(id);
    if (!tv) return;
    reads++;
    tv.name = name;
    draw();
  }

  function patch(id, name) {
    return MM.api.patch('/api/tvs/' + id, { name: name }).catch(function (err) {
      // Only what a body holds is refused with details.
      if (err.data && Array.isArray(err.data.detail)) err.data = { message: BAD_NAME };
      throw err;
    });
  }

  function naming(tv, o) {
    var input = el('input', 'gl-field', null, {
      type: 'text', maxlength: '40', autocomplete: 'off', 'aria-label': 'Name', placeholder: o.placeholder,
      autofocus: '', 'data-changes': '',
    });
    input.value = o.value;
    var id = tv.id;
    var was = tv.name;
    var sheet = MM.parts.sheet({ title: o.title, ok: o.ok, body: [input], waiting: 'Saving…' }, function () {
      // As the server keeps it, or an Undo would look for another name.
      var name = input.value.trim().replace(/\s+/g, ' ');
      if (!name) {
        input.focus();
        return false;
      }
      if (name === was) return true;
      function has() {
        return fetch().then(function (got) { return got.some(function (t) { return t.id === id && t.name === name; }); });
      }
      return MM.save.through({
        send: function () { return patch(id, name); },
        back: function () { return patch(id, was); },
        revert: function () { rename(id, was); },
        ask: has,
        still: function () {
          return has().then(function (yes) {
            if (!yes) load();
            return yes;
          });
        },
        said: o.said(name),
      }).then(function (result) {
        if (result.saved) rename(id, name);
        return result.saved;
      });
    });
    return sheet;
  }

  /* ── Unpairing ── */

  // The focus goes to what is left, once the dialog has given it back to a button that is gone.
  function refocus() {
    setTimeout(function () {
      if (document.activeElement && document.activeElement !== document.body && document.activeElement.isConnected) return;
      var to = wall.querySelector('[data-tv]') || pairing;
      to.focus({ preventScroll: true });
    }, 0);
  }

  function unpair(o) {
    var gone = false;
    var sheet = MM.parts.sheet({
      title: o.title, text: o.text, ok: 'Unpair', danger: true, waiting: 'Unpairing…',
      onClose: function () { if (gone) refocus(); },
    }, function () {
      return MM.reauth.run(function () { return MM.api.delete(o.url); }, { what: 'unpair a TV' }).catch(function (err) {
        // Unpaired already is what was asked for.
        if (err.error !== 'not_found') throw err;
      }).then(function () {
        gone = true;
        reads++;
        o.done();
        draw();
        MM.parts.say(o.said);
      }, function (err) {
        if (err.error !== 'reauth_cancelled') {
          MM.parts.say(MM.api.messageOf(err, 'Couldn’t unpair it. Try again.'), { error: true });
        }
        return false;
      });
    });
    return sheet;
  }

  // For one of the people it is paired for; the others keep it.
  function unpairOne(tv, who) {
    var rest = tv.people.filter(function (p) { return p !== who; });
    unpair({
      title: 'Unpair ' + tv.name + ' for ' + who + '?',
      text: 'It stays paired for ' + join(rest) + '. To come back, ' + who + ' needs a new code.',
      url: '/api/tvs/' + tv.id + '/people/' + encodeURIComponent(who),
      said: tv.name + ' is unpaired for ' + who,
      done: function () {
        var now = find(tv.id);
        if (now) now.people = rest;
      },
    });
  }

  function unpairAll(tv) {
    var shared = tv.people.length > 1;
    // A viewer's unpair takes only themself off a TV that others are on.
    var others = !admin && shared ? tv.people.filter(function (p) { return p !== me; }) : null;
    unpair({
      title: 'Unpair ' + tv.name + '?',
      text: others ? 'It stays paired for ' + join(others) + '. To come back, you need a new code.'
        : 'It stops playing, and needs a new code to come back.',
      url: '/api/tvs/' + tv.id + (admin && shared ? '?everyone=1' : ''),
      said: tv.name + ' is unpaired',
      done: function () {
        tvs = tvs.filter(function (t) { return t.id !== tv.id; });
        if (MM.tvRemote) MM.tvRemote.drop(tv.id);
      },
    });
  }

  function options(button, tv) {
    var each = admin && tv.people.length > 1;
    var items = [{ value: 'name', label: 'Rename', icon: 'i-pencil', changes: true }].concat(
      each ? tv.people.map(function (p) { return { value: 'one:' + p, label: 'Unpair for ' + p, icon: 'i-link-slash', changes: true }; }) : [],
      { value: 'all', label: each ? 'Unpair for everyone' : 'Unpair', icon: 'i-link-slash', danger: true, changes: true });
    MM.parts.menu(button, items, null, function (value) {
      if (value === 'name') {
        naming(tv, {
          title: 'Rename ' + tv.name, ok: 'Rename', value: tv.name,
          said: function (n) { return 'Renamed to ' + n; },
        });
      } else if (value === 'all') unpairAll(tv);
      else unpairOne(tv, value.slice(4));
    });
  }

  /* ── Pairing ── */

  function paired(got) {
    load();
    setTimeout(load, CALLS_MS);
    // One that others are paired with keeps the name they gave it.
    var named = got.people && got.people.length > 1;
    var toast = window.UIFeedback.toast('The TV is paired', {
      dialog: document.querySelector('#you .you__panel'),
      action: named ? undefined : {
        label: 'Name it',
        onClick: function () {
          naming({ id: got.id, name: got.name }, {
            title: 'Name the TV', ok: 'Save', value: '', placeholder: 'Living room',
            said: function (n) { return n + ' is ready'; },
          });
        },
      },
    });
    var press = toast.querySelector('.ui-toast__action');
    if (press) press.setAttribute('data-changes', '');
    toast.insertBefore(MM.dom.icon('i-check'), toast.firstChild);
  }

  function mine(list) {
    return list.filter(function (t) { return t.people.indexOf(me) !== -1; });
  }

  function pair() {
    // A TV of mine that the list did not have as the dialog opened is the one just paired.
    var had = tvs && mine(tvs).map(function (t) { return t.id; });
    function find() {
      if (!had) return Promise.resolve(null);
      return fetch().then(function (got) {
        return mine(got).filter(function (t) { return had.indexOf(t.id) === -1; })[0];
      });
    }
    MM.panel.pair.open({ address: root.getAttribute('data-address'), paired: paired, find: find });
  }

  pairing.addEventListener('click', function () {
    if (pairing.getAttribute('aria-disabled') !== 'true') pair();
  });

  /* ── Chromecast, for an admin ── */

  var slot = root.querySelector('[data-tv-cast]');
  var cast = null;

  function on(value) { return value === true || value === 'true'; }

  if (slot) {
    MM.save.keys('tvs', ['google_cast_enabled']);
    var toggle = MM.controls.toggle({
      label: 'Allow Chromecast', value: false,
      onChange: function (value) {
        MM.save.put({ google_cast_enabled: value }, {
          control: cast, said: value ? 'Chromecast is allowed' : 'Chromecast is off',
        });
      },
    });
    cast = { el: toggle.el, set: function (v) { toggle.set(on(v)); }, rest: toggle.rest };
    toggle.el.setAttribute('aria-describedby', 'tv-cast-says');
    // It shows nothing that can be pressed until it is known how it stands.
    toggle.rest(true);
    slot.appendChild(toggle.el);
  }

  function readCast() {
    MM.save.values().then(function (values) {
      cast.rest(false);
      cast.set(values.google_cast_enabled);
    }, function () { /* the line over the panel says mediaman isn’t answering */ });
  }

  /* ── The page ── */

  var opening = false; // pairing was asked for by its address, and waits for this page

  document.addEventListener('mm:you-hidden', function (e) {
    if (e.detail && e.detail.group === 'tvs') opening = false;
  });

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'tvs') return;
    // The address of pairing is this page with the dialog open. The step there may be one Back
    // in the history, which would close a dialog opened before it has been taken.
    if (d.path === 'tvs/pair') {
      opening = true;
      setTimeout(function () { MM.you.go('tvs', { replace: true }); }, 0);
      return;
    }
    load();
    if (cast) readCast();
    if (opening) setTimeout(pair, 0);
    opening = false;
  });

  MM.panel.tvs = { load: load };
})();
