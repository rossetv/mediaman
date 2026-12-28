/* MM.panel.people: who uses mediaman. A face and a line each, "Add a person", and how long people
   stay signed in. One person's page is panel/person.js's.

   read() -> Promise<{users, current}>   GET /api/users
   face(url, size, travel)   a round picture; *travel* names it, for the way to a person's page
   day(iso, month)           "today", "yesterday", "Tuesday", else "7 Dec" (*month*: "long")

   Needs core/api.js, core/dom.js, panel/save.js, panel/parts.js and watch/you.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;

  var NUMBERS = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine'];
  var KEEP = {
    anywhere: 'A phone stays signed in away from home.',
    same_network: 'Safer, but leaving the network signs out.',
    off: 'A sign-in lasts a day.',
  };
  var ROLES = [['viewer', 'Viewer'], ['admin', 'Admin']];
  var WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

  var names = {}; // by id, for the title of a person's page
  var lines = {}; // by id: the latest thing each person played
  var drawn = ''; // the list as drawn, so a read that changes nothing moves nothing
  var fresh = null; // whoever was just added

  MM.save.keys('people', ['keep_signed_in']);

  function read() {
    return MM.api.get('/api/users').then(function (data) {
      (data.users || []).forEach(function (u) { names[u.id] = u.username; });
      return data;
    });
  }

  function face(url, size, travel) {
    var src = url || '';
    if (src.indexOf('/api/avatars/') === 0) src += '&s=' + size;
    var img = el('img', null, null, { src: src, alt: '', decoding: 'async', 'data-broken-on-error': '' });
    return el('span', 'gl-face', img, { 'data-v': travel || null, 'aria-hidden': 'true' });
  }

  function day(iso, month) {
    var at = new Date(iso);
    if (isNaN(at)) return '';
    var now = new Date(Date.now());
    var days = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(at).setHours(0, 0, 0, 0)) / 864e5);
    if (days <= 0) return 'today';
    if (days === 1) return 'yesterday';
    if (days < 7) return WEEKDAYS[at.getDay()];
    var parts = { day: 'numeric', month: month || 'short' };
    if (at.getFullYear() !== now.getFullYear()) parts.year = 'numeric';
    return at.toLocaleDateString('en-GB', parts);
  }

  function part(id) { return D.querySelector('[data-pp-list="' + id + '"]'); }

  /* ---- the list ---- */

  function watchedLine(play) {
    var when = day(play.created_at);
    if (when === 'today' && new Date(play.created_at).getHours() >= 18) when = 'tonight';
    else if (when && when !== 'today' && when !== 'yesterday') when = 'on ' + when;
    var did = play.action_label || 'watched';
    return did.charAt(0).toUpperCase() + did.slice(1) + ' ' + play.title + (when ? ' ' + when : '');
  }

  // A name that begins with the mark of mediaman's own or of a removed account is doubled.
  function whose(name) { return name.charAt(0) === '~' ? '~' + name : name; }

  function latest(user) {
    var query = new URLSearchParams({ user: whose(user.username), action: 'plays', per_page: '1' });
    return MM.api.get('/api/history?' + query).then(function (data) {
      var play = (data.items || [])[0];
      lines[user.id] = play ? watchedLine(play) : '';
      var line = D.querySelector('[data-pp-line="' + user.id + '"]');
      if (line) line.textContent = lines[user.id];
    }, function () {}); // The line is an extra: without it the row still leads to the page.
  }

  function row(user, own) {
    var line = el('small', null, lines[user.id], { 'data-pp-line': user.id });
    return el('a', 'gl-row' + (user.id === fresh ? ' pp-new' : ''), [
      face(user.avatar_url, 224, 'face-' + user.id),
      el('span', 'gl-row__t', [user.username, own && el('span', 'pp-you', 'you'), line]),
      el('span', 'gl-row__v', user.role === 'admin' ? 'Admin' : 'Viewer'),
      icon('i-chevron-right'),
    ], { href: own ? '/?you=profile' : '/?you=settings/users/' + user.id });
  }

  function draw(data) {
    var list = part('list');
    if (!list) return;
    var users = data.users || [];
    var said = JSON.stringify([users.map(function (u) { return [u.id, u.username, u.role, u.avatar_url]; }), data.current]);
    if (said !== drawn) {
      drawn = said;
      var held = list.contains(D.activeElement) && D.activeElement.getAttribute('href');
      var n = users.length;
      part('count').textContent = (NUMBERS[n] || n) + (n === 1 ? ' person' : ' people');
      list.replaceChildren.apply(list, users.map(function (u) { return row(u, u.username === data.current); }));
      fresh = null;
      var back = held && list.querySelector('[href="' + held + '"]');
      if (back) back.focus({ preventScroll: true });
    }
    users.forEach(latest);
  }

  function load() {
    var list = part('list');
    var failed = part('failed');
    if (!list) return Promise.resolve();
    return read().then(function (data) {
      failed.replaceChildren();
      draw(data);
    }, function () {
      if (drawn) return;
      failed.replaceChildren(MM.parts.note({ tone: 'line', title: 'Couldn’t load the people.', action: { label: 'Try again', onPress: load } }));
    });
  }

  /* ---- keep me signed in ---- */

  function keepControl(select) {
    return {
      el: select,
      set: function (value) {
        select.value = value;
        part('keep-sub').textContent = KEEP[value] || '';
      },
      rest: function (on) {
        if (on) select.setAttribute('aria-disabled', 'true');
        else select.removeAttribute('aria-disabled');
      },
    };
  }

  function keepSignedIn() {
    var select = part('keep');
    if (!select) return;
    var control = keepControl(select);
    MM.save.values().then(function (values) {
      control.set(KEEP[values.keep_signed_in] ? values.keep_signed_in : 'anywhere');
    }, function () {});
    if (select.hasAttribute('data-wired')) return;
    select.setAttribute('data-wired', '');
    select.addEventListener('change', function () {
      var value = select.value;
      part('keep-sub').textContent = KEEP[value];
      var label = Array.prototype.filter.call(select.querySelectorAll('option'), function (o) { return o.getAttribute('value') === value; })[0];
      MM.save.put({ keep_signed_in: value }, { control: control, said: 'Keep me signed in: ' + (label ? label.textContent : value) });
    });
  }

  /* ---- adding one ---- */

  function field(label, input) {
    return el('label', null, [el('span', 'pp-lbl', label), input]);
  }

  // Where a refusal is said: under the field it is about, or at the foot of the dialog.
  function why(id) { return el('p', 'st-said', null, { id: id, role: 'alert' }); }

  function refuse(at, input, words) {
    at.replaceChildren(icon('i-triangle-exclamation'), el('span', null, words));
    if (!input) return false;
    input.classList.remove('is-wrong');
    input.getBoundingClientRect(); // the shake starts again
    input.classList.add('is-wrong');
    input.setAttribute('aria-invalid', 'true');
    input.focus();
    return false;
  }

  function settle(input, at) {
    input.classList.remove('is-wrong');
    input.removeAttribute('aria-invalid');
    at.replaceChildren();
  }

  function roleSwitch() {
    return el('div', 'pp-seg', ROLES.map(function (r) {
      var radio = el('input', null, null, { type: 'radio', name: 'pp-role', value: r[0] });
      radio.checked = r[0] === 'viewer';
      return el('label', null, [radio, r[1]]);
    }), { role: 'radiogroup', 'aria-label': 'Role' });
  }

  // The drawing the next account is likely to get: the server picks it by the account's number.
  function likelyFace() {
    var next = Object.keys(names).reduce(function (top, id) { return Math.max(top, +id); }, 0) + 1;
    var n = next * 7 % 10 + 1;
    return face('/static/avatars/avatar-' + (n < 10 ? '0' : '') + n + '.svg', 224);
  }

  function add() {
    var name = el('input', 'gl-field', null, { type: 'text', maxlength: '64', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', autofocus: '', 'aria-describedby': 'pp-why-name' });
    var password = el('input', 'gl-field', null, { type: 'password', autocomplete: 'new-password', 'aria-describedby': 'pp-why-pass' });
    var nameWhy = why('pp-why-name');
    var passWhy = why('pp-why-pass');
    var restWhy = why('pp-why-rest');
    var seg = roleSwitch();
    name.addEventListener('input', function () { settle(name, nameWhy); restWhy.replaceChildren(); });
    password.addEventListener('input', function () { settle(password, passWhy); restWhy.replaceChildren(); });

    function send() {
      var username = name.value.trim();
      var pass = password.value;
      settle(name, nameWhy);
      settle(password, passWhy);
      restWhy.replaceChildren();
      if (username.length < 3) return refuse(nameWhy, name, 'Username must be at least 3 characters.');
      if (pass.length < 12) return refuse(passWhy, password, 'Too short. Add ' + (12 - pass.length === 1 ? 'one more character.' : (12 - pass.length) + ' more characters.'));
      var chosen = Array.prototype.filter.call(seg.querySelectorAll('input'), function (r) { return r.checked; })[0];
      return MM.reauth.run(function () {
        return MM.api.post('/api/users', { username: username, password: pass, role: chosen ? chosen.getAttribute('value') : 'viewer' });
      }, { what: 'add a person' }).then(function () {
        password.value = '';
        MM.parts.say(username + ' can sign in now');
        read().then(function (data) {
          var made = (data.users || []).filter(function (u) { return u.username === username; })[0];
          fresh = made ? made.id : null;
          draw(data);
        }, function () {});
        return true;
      }, function (err) {
        if (err && err.error === 'reauth_cancelled') return false;
        var words = MM.api.messageOf(err, 'Couldn’t add the person. Try again.');
        if (err && err.status === 409) return refuse(nameWhy, name, 'That username is taken.');
        if (err && err.error === 'invalid_username') return refuse(nameWhy, name, words);
        if (err && err.issues && err.issues.length) return refuse(passWhy, password, err.issues.join(' '));
        return refuse(restWhy, null, words);
      });
    }

    MM.parts.sheet({
      title: 'Add a person', ok: 'Add', waiting: 'Adding…',
      body: [
        el('div', 'pp-who', [likelyFace(), field('Name', name)]), nameWhy,
        el('span', 'pp-lbl', 'Role'), seg,
        field('First password', password), passWhy,
        el('p', 'pp-fine', '12 characters or more. They choose their own when they sign in.'), restWhy,
      ],
    }, send);
  }

  D.addEventListener('click', function (e) {
    var button = e.target.closest && e.target.closest('[data-pp-add]');
    if (button && button.getAttribute('aria-disabled') !== 'true') add();
  });

  MM.you.frame('settings/users', {
    title: function (path) { return names[path.split('/')[2]] || null; },
  });

  D.addEventListener('mm:you-shown', function (e) {
    if (!e.detail || e.detail.group !== 'people' || e.detail.path !== 'settings/users') return;
    load();
    keepSignedIn();
  });

  MM.panel = MM.panel || {};
  MM.panel.people = { read: read, face: face, day: day };
})();
