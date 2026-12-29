/* One person's page: who they are, what they watched lately and asked for, what they can do and
   their sign-in. Asking for titles and the weekly email are saved at once, with Undo; the rest
   asks first where it cannot be taken back.

   Needs core/api.js, core/dom.js, core/reauth.js, downloads/say.js, panel/save.js,
   panel/parts.js, panel/controls.js, panel/people.js and watch/you.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var people = MM.panel.people;

  var PLACE = /^settings\/users\/(\d{1,18})$/;

  var on = null; // the id on show
  var drawn = ''; // what is drawn, so a read that changes nothing moves nothing

  function box() { return D.querySelector('[data-pp-one]'); }

  function quoted(names) {
    return names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
  }

  function since(iso) {
    var at = new Date(iso);
    var now = new Date(Date.now());
    if (isNaN(at)) return '';
    if (at.toDateString() === now.toDateString()) return 'Added today';
    var parts = { month: 'long' };
    if (at.getFullYear() !== now.getFullYear()) parts.year = 'numeric';
    return 'Here since ' + at.toLocaleDateString('en-GB', parts);
  }

  function capital(word) { return word.charAt(0).toUpperCase() + word.slice(1); }

  function title(words, link) { return el('h3', 'gl-title', [words, link]); }

  function row(label, sub, control) {
    return el('div', 'setg-row', [
      el('div', null, [el('div', 'setg-row-lbl', label), sub && el('div', 'setg-row-sub', sub)]),
      el('div', null, control),
    ]);
  }

  function button(words, key, run) {
    var b = el('button', 'gl-btn', words, { type: 'button', 'data-pp': key, 'data-changes': '' });
    b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') run(b); });
    return b;
  }

  function poster(url) {
    var img = url ? el('img', null, null, { src: url, alt: '', loading: 'lazy', decoding: 'async', 'data-broken-on-error': '' }) : null;
    return el('span', 'gl-poster', img, { 'aria-hidden': 'true' });
  }

  /* ---- what they watched and asked for ---- */

  function watched(page) {
    if (!page.watched.length) return [];
    var link = el('a', 'gl-link', 'All of ' + page.username + '’s activity', {
      href: '/?' + new URLSearchParams({ you: 'history', h: new URLSearchParams({ user: page.username.charAt(0) === '~' ? '~' + page.username : page.username }).toString() }),
    });
    return [
      title('Watched lately', link),
      el('ul', 'pp-films', page.watched.map(function (w) {
        var when = people.day(w.at, 'long');
        if (when === 'today' && new Date(w.at).getHours() >= 18) when = 'tonight';
        return el('li', null, [poster(w.poster_url), el('b', null, w.title), el('small', null, capital(when))]);
      })),
    ];
  }

  // The words the Downloads list has for it, told as that person's own list is.
  function askedRow(item) {
    var say = MM.downloads.say(item, null, '');
    var when = item.state === 'downloading' && !say.soft ? say.when + ' left' : say.when;
    var season = item.kind !== 'show' ? '' : typeof item.season === 'number' ? (item.season ? 'Season ' + item.season : 'Specials')
      : (item.seasons || []).length > 1 ? item.seasons.length + ' seasons' : '';
    return el('a', 'gl-row', [
      poster(item.poster_url),
      el('span', 'gl-row__t', [item.title, season && el('small', null, season)]),
      el('span', 'gl-row__v', when),
      icon('i-chevron-right'),
    // Ready, it has left Downloads.
    ], { href: (item.state === 'ready' && item.href) || '/?you=downloads' });
  }

  function asked(page) {
    if (!page.asked.length) return [];
    return [title('Asked for'), el('div', 'gl-group pp-ask', page.asked.map(askedRow))];
  }

  /* ---- what they can do ---- */

  function roleWords(page) {
    if (page.role === 'admin') return 'Looks after mediaman with you';
    return page.may_ask ? 'Watches, and asks for titles' : 'Watches';
  }

  function changeRole(who, control, role) {
    var name = who.page.username;
    var was = who.page.role;
    if (role === was) return;
    var yes = role !== 'admin' ? Promise.resolve(true) : MM.parts.confirm({
      title: 'Make ' + name + ' an admin?',
      text: who.page.claudes ? 'They are signed out, and their Claude is disconnected. They can connect it again in Profile.'
        : 'They are signed out and sign in again.',
      ok: 'Make admin',
    });
    yes.then(function (ok) {
      if (!ok) return control.set(was);
      control.rest(true);
      return MM.reauth.run(function () {
        return MM.api.patch('/api/users/' + who.id + '/role', { role: role });
      }, { what: 'change ' + name + '’s role' }).then(function () {
        MM.parts.say(name + ' is now ' + (role === 'admin' ? 'an admin' : 'a viewer'));
      }, function (err) {
        control.set(was);
        if (err && err.error === 'reauth_cancelled') return;
        MM.parts.say(MM.api.messageOf(err, 'Couldn’t change the role. Try again.'), { error: true });
      }).then(function () {
        control.rest(false);
        return load(who.id);
      });
    });
  }

  // A switch saved at once, with Undo. *stored* reads what the server holds.
  function saveSwitch(who, control, value, key, send, stored, said, changed) {
    // What the server last said it holds: a switch flipped earlier may not have been taken.
    var held = who.held || (who.held = {});
    if (!(key in held)) held[key] = !value;
    var before;
    function put(v) {
      return send(v).then(function (got) { held[key] = v; return got; });
    }
    function set(v) {
      who.page[key] = v;
      control.set(v);
      if (changed) changed();
    }
    who.page[key] = value;
    if (changed) changed();
    drawn = 'changed'; // no longer what was last read, so the next read draws again
    function holds() { return stored().then(function (v) { held[key] = v; return v === value; }); }
    var how = {
      send: function () {
        before = held[key];
        how.undo = before !== value; // read as the save ends: held already, nothing to undo
        return put(value);
      },
      back: function () { return put(before); },
      revert: function () {
        set(held[key]);
        // Drawn again since, it has other switches. Read otherwise, a slow answer could undo a later one.
        if (!box().contains(control.el)) load(who.id);
      },
      said: said,
      ask: holds,
      still: function () {
        return holds().then(function (yes) {
          if (!yes) load(who.id);
          return yes;
        });
      },
    };
    MM.save.through(how);
  }

  function askSwitch(who, changed) {
    var name = who.page.username;
    var control = MM.controls.toggle({
      label: 'Ask for titles',
      value: who.page.may_ask,
      onChange: function (value) {
        saveSwitch(who, control, value, 'may_ask',
          function (v) { return MM.api.patch('/api/users/' + who.id + '/asking', { allowed: v }); },
          function () {
            return people.read().then(function (data) {
              return (data.users.filter(function (u) { return u.id === who.id; })[0] || {}).may_ask;
            });
          },
          name + (value ? ' can ask for titles' : ' can’t ask for titles'), changed);
      },
    });
    control.el.setAttribute('data-pp', 'asks');
    return control.el;
  }

  function weeklyRow(who) {
    var name = who.page.username;
    if (!who.page.email) {
      return row('Weekly email', 'Needs an email address', button('Add an address', 'weekly', function () { email(who); }));
    }
    var control = MM.controls.toggle({
      label: 'Weekly email',
      value: who.page.weekly,
      onChange: function (value) {
        saveSwitch(who, control, value, 'weekly',
          function (v) { return MM.api.put('/api/users/' + who.id + '/weekly', { on: v }); },
          function () { return MM.api.get('/api/users/' + who.id + '/page').then(function (p) { return p.weekly; }); },
          name + (value ? ' gets the weekly email' : ' no longer gets it'));
      },
    });
    control.el.setAttribute('data-pp', 'weekly');
    return row('Weekly email', '', control.el);
  }

  function can(who) {
    var name = who.page.username;
    var sub = el('div', 'setg-row-sub', roleWords(who.page));
    function retell() { MM.dom.setText(sub, roleWords(who.page)); }
    var control = MM.controls.choice({
      label: 'Role of ' + name,
      value: who.page.role,
      options: [['viewer', 'Viewer'], ['admin', 'Admin']],
      onChange: function (role) { changeRole(who, control, role); },
    });
    control.el.setAttribute('data-pp', 'role');
    var role = row('Role', '', control.el);
    role.firstChild.appendChild(sub);
    return [
      title('What ' + name + ' can do'),
      el('div', 'gl-group', [role, row('Ask for titles', '', askSwitch(who, retell)), weeklyRow(who)]),
    ];
  }

  /* ---- signing in ---- */

  // What a sent change answers, or undefined where it was not made: said, unless backed out of.
  function sent(request, what, failed) {
    return MM.reauth.run(request, { what: what }).then(function (data) { return data || true; }, function (err) {
      if (!(err && err.error === 'reauth_cancelled')) MM.parts.say(MM.api.messageOf(err, failed), { error: true });
    });
  }

  function email(who) {
    var name = who.page.username;
    var had = who.page.email;
    var input = el('input', 'gl-field', null, {
      type: 'email', autocomplete: 'off', spellcheck: 'false', maxlength: '320', 'aria-label': 'Email address',
      'aria-describedby': 'pp-why-email', placeholder: name + '@example.com',
    });
    input.value = had || '';
    var why = el('p', 'st-said', null, { id: 'pp-why-email', role: 'alert' });
    function refuse(words) {
      why.replaceChildren(icon('i-triangle-exclamation'), el('span', null, words));
      input.classList.remove('is-wrong');
      input.getBoundingClientRect(); // the shake starts again
      input.classList.add('is-wrong');
      input.setAttribute('aria-invalid', 'true');
      input.focus();
      return false;
    }
    input.addEventListener('input', function () {
      input.classList.remove('is-wrong');
      input.removeAttribute('aria-invalid');
      why.replaceChildren();
    });
    MM.parts.sheet({
      title: had ? 'Change the address' : 'Add an address',
      text: 'Emails for ' + name + ' go here.',
      body: [input, why],
      waiting: 'Saving…',
    }, function () {
      var address = input.value.trim();
      if (!/^\S+@\S+\.\S+$/.test(address)) return refuse('Enter an email address.');
      return MM.reauth.run(function () {
        return MM.api.patch('/api/users/' + who.id + '/email', { email: address });
      }, { what: 'change ' + name + '’s email' }).then(function (res) {
        MM.parts.say(name + '’s email is now ' + res.email);
        load(who.id);
        return true;
      }, function (err) {
        if (err && err.error === 'reauth_cancelled') return false;
        return refuse(MM.api.messageOf(err, 'Couldn’t save. Try again.'));
      });
    });
  }

  function copy(password, sheet) {
    MM.dom.copyText(password).then(function () {
      sheet.close();
      MM.parts.say('Copied');
    }, function () {
      MM.parts.say('Couldn’t copy. Select it and copy it yourself.', { error: true });
    });
  }

  function passwordForNow(name, password) {
    var sheet = MM.parts.sheet({
      title: 'A password for now',
      text: 'Give it to ' + name + '. It is shown only this once.',
      ok: 'Done',
      no: 'Copy',
      changes: false,
      body: el('div', 'pp-code', el('code', null, password)),
    });
    // Copy stays open where it fails, as the password is nowhere else.
    sheet.el.addEventListener('click', function (e) {
      if (!e.target.closest('[data-no]')) return;
      e.stopPropagation();
      copy(password, sheet);
    }, true);
  }

  function reset(who) {
    var name = who.page.username;
    MM.parts.confirm({
      title: 'Reset ' + name + '’s password?',
      text: name + ' is signed out everywhere, and chooses a new one at the next sign-in.',
      ok: 'Reset',
    }).then(function (ok) {
      if (!ok) return;
      sent(function () { return MM.api.post('/api/users/' + who.id + '/reset-password', {}); },
        'reset ' + name + '’s password', 'Couldn’t reset the password. Try again.').then(function (data) {
        if (!data) return;
        passwordForNow(name, data.password);
        load(who.id);
      });
    });
  }

  function signOutWords(page) {
    var n = page.devices;
    var on = n === 0 ? [] : [n === 1 ? 'the one device' : n === 2 ? 'both devices' : 'all ' + n + ' devices'];
    if (page.tvs.length) on.push((page.tvs.length === 1 ? 'the TV ' : 'the TVs ') + quoted(page.tvs));
    if (page.claudes) on.push(page.claudes === 1 ? 'their connected Claude' : 'their ' + page.claudes + ' connected Claudes');
    var last = on.pop();
    var said = !last ? '' : 'On ' + (on.length ? on.join(', ') + ' and ' : '') + last + '. ';
    return said + 'The password stays the same.';
  }

  function signOut(who) {
    var name = who.page.username;
    MM.parts.confirm({ title: 'Sign ' + name + ' out?', text: signOutWords(who.page), ok: 'Sign out' }).then(function (ok) {
      if (!ok) return;
      sent(function () { return MM.api.post('/api/users/' + who.id + '/sign-out', {}); },
        'sign ' + name + ' out', 'Couldn’t sign ' + name + ' out. Try again.').then(function (data) {
        if (!data) return;
        MM.parts.say(name + ' is signed out');
        load(who.id);
      });
    });
  }

  function unlink(who) {
    var name = who.page.username;
    MM.parts.confirm({
      title: 'Unlink ' + name + '’s Plex account?',
      text: 'The plays copied from it, and the recommendations made from them, are deleted here. Nothing changes in Plex.',
      ok: 'Unlink',
      danger: true,
    }).then(function (ok) {
      if (!ok) return;
      sent(function () {
        // Already unlinked elsewhere is unlinked.
        return MM.api.delete('/api/users/' + who.id + '/plex-link').catch(function (err) {
          if (!err || err.status !== 404) throw err;
        });
      }, 'unlink ' + name + '’s Plex account', 'Couldn’t unlink. Try again.').then(function (data) {
        if (!data) return;
        MM.parts.say('Plex account unlinked');
        load(who.id);
      });
    });
  }

  function remove(who) {
    var name = who.page.username;
    MM.parts.confirm({
      title: 'Remove ' + name + '?',
      text: name + ' is signed out and can’t come back. What they asked for stays. This can’t be undone.',
      ok: 'Remove',
      danger: true,
    }).then(function (ok) {
      if (!ok) return;
      sent(function () { return MM.api.delete('/api/users/' + who.id); },
        'remove ' + name, 'Couldn’t remove ' + name + '. Try again.').then(function (data) {
        if (!data) return;
        drawn = '';
        MM.you.up();
        MM.parts.say(name + ' is removed');
      });
    });
  }

  function signIn(who) {
    var page = who.page;
    var on = [[page.devices, 'device'], [page.tvs.length, 'TV']]
      .filter(function (of) { return of[0]; })
      .map(function (of) { return of[0] + ' ' + of[1] + (of[0] > 1 ? 's' : ''); })
      .join('\u00a0\u00b7\u00a0');
    var where = on || (page.claudes ? 'Only a connected Claude' : 'Nowhere now');
    var rows = [
      page.email && row('Email address', page.email, button('Change', 'email', function () { email(who); })),
      row('Password', '', button('Reset', 'reset', function () { reset(who); })),
      row('Signed in', where, on || page.claudes ? button('Sign out', 'out', function () { signOut(who); }) : null),
      who.linked && row('Plex account', 'Linked', button('Unlink', 'plex', function () { unlink(who); })),
    ];
    var out = button('Remove ' + page.username, 'remove', function () { remove(who); });
    out.classList.add('gl-btn--delete');
    return [title('Signing in'), el('div', 'gl-group', rows), el('div', 'pp-out', out)];
  }

  /* ---- the page ---- */

  function head(who) {
    var page = who.page;
    return el('div', 'pp-head', [
      people.face(page.avatar_url, 400, 'face-' + who.id),
      el('div', 'gl-lead', [
        el('h3', null, page.username),
        el('p', null, (page.role === 'admin' ? 'Admin' : 'Viewer') + (page.email ? ', ' + page.email : '')),
        el('p', 'pp-since', since(page.created_at)),
      ]),
    ]);
  }

  function draw(who) {
    var here = box();
    var said = JSON.stringify([who.page, who.linked]);
    if (said === drawn) return;
    drawn = said;
    var held = here.contains(D.activeElement) && D.activeElement.getAttribute('data-pp');
    here.replaceChildren.apply(here, [head(who)].concat(watched(who.page), asked(who.page), can(who), signIn(who)));
    var back = held && here.querySelector('[data-pp="' + held + '"]');
    if (back) back.focus({ preventScroll: true });
  }

  function gone() {
    drawn = '';
    box().replaceChildren(MM.parts.note({
      title: 'This person isn’t here any more.',
      action: { label: 'People', go: 'settings/users' },
    }));
  }

  function load(id) {
    var page = MM.api.get('/api/users/' + id + '/page');
    return Promise.all([people.read(), page]).then(function (got) {
      if (on !== id) return;
      var user = got[0].users.filter(function (u) { return u.id === id; })[0];
      if (!user) return gone();
      // Your own page is your Profile.
      if (user.username === got[0].current) return MM.you.go('profile', { replace: true });
      var shown = got[1];
      shown.may_ask = user.may_ask;
      MM.you.retitle();
      draw({ id: id, page: shown, linked: !!user.plex_linked_at });
    }, function (err) {
      if (on !== id) return;
      if (err && err.status === 404) return gone();
      if (drawn) return;
      box().replaceChildren(MM.parts.note({
        title: 'Couldn’t load this person.',
        action: { label: 'Try again', onPress: function () { load(id); } },
      }));
    });
  }

  D.addEventListener('mm:you-shown', function (e) {
    var at = e.detail && e.detail.group === 'people' && PLACE.exec(e.detail.path);
    if (!at) return;
    var id = +at[1];
    if (id !== on) {
      drawn = '';
      box().replaceChildren();
    }
    on = id;
    load(id);
  });
})();
