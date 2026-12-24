/**
 * settings/users.js — Users settings module.
 *
 * Responsibilities:
 *   - User list rendering (GET /api/users), with adds, role changes and
 *     deletes applied to the rows in place; a list that could not load offers Try again
 *   - Add user form (#add-user-form, #btn-add-user) with its Viewer/Admin switch
 *   - Role change per user, from the role in their row (PATCH /api/users/{id}/role + MM.reauth.run)
 *   - The other actions on a user, in a menu under the row's ⋯ button:
 *     - Email, in a form in their row (PATCH /api/users/{id}/email + MM.reauth.run)
 *     - Reset password (POST /api/users/{id}/reset-password + MM.reauth.run),
 *       whose temporary password shows once in their row, with Copy
 *     - Unlink their Plex account (DELETE /api/users/{id}/plex-link)
 *     - Delete user flow (UIFeedback.confirm + MM.reauth.run)
 *
 * Cross-module dependencies:
 *   MM.api     (core/api.js)
 *   MM.dom     (core/dom.js)
 *   MM.reauth  (core/reauth.js)
 *   MM.settings.rows (settings/rows.js)
 *   MM.password (password-form.js)
 *
 * Exposes:
 *   MM.settings.users.init()
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  // A shut menu fades for --dur-fast (150 ms) before it is hidden.
  var MENU_FADE_MS = 160;

  MM.settings.users = {

    init: function () {

      var rows = MM.settings.rows;
      var holdFocus = rows.holdFocus;
      var userList = document.getElementById('user-list');
      var currentUser = '';

      var make = window.MM.dom.el;
      // The password dialog is worded one way wherever it asks.
      var YOURS = { title: 'Confirm it’s you' };

      function reducedMotion() {
        return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      }

      function loadUsers() {
        return MM.api.get('/api/users')
          .then(function (data) {
            currentUser = data.current;
            return data.users || [];
          });
      }

      function showUsers() {
        return loadUsers()
          .then(function (users) {
            if (!userList) return;
            userList.replaceChildren();
            if (!users.length) { userList.appendChild(rows.note('No users yet.')); return; }
            users.forEach(function (user) { userList.appendChild(buildRow(user)); });
          })
          .catch(function () {
            if (userList) userList.replaceChildren(rows.note('Couldn’t load users.', 'err', showUsers));
          });
      }

      // A new user is added to the list as it stands, so focus and scroll stay put.
      function appendNewUsers(users) {
        if (!userList) return;
        // Each new row goes right after the row the server lists before it.
        var prev = null;
        users.forEach(function (user) {
          var existing = userList.querySelector('.usr-row[data-user-id="' + user.id + '"]');
          if (existing) { prev = existing; return; }
          // The list's own line ("No users yet."), not the notes inside a row's forms.
          Array.prototype.slice.call(userList.children).forEach(function (m) {
            if (m.classList.contains('fld-sub')) m.remove();
          });
          var row = buildRow(user);
          userList.insertBefore(row, prev ? prev.nextSibling : userList.firstChild);
          prev = row;
          rows.enter(row);
        });
      }

      function avatar(user) {
        var el = make('span', 'avatar avatar--pic');
        el.setAttribute('aria-hidden', 'true');
        var img = document.createElement('img');
        img.alt = '';
        img.loading = 'lazy';
        img.decoding = 'async';
        var url = user.avatar_url;
        /* Drawn 38px wide: asked for at the size up from 3 times that (phones are 3x). */
        if (url && url.indexOf('/api/avatars/') === 0) url += '&s=224';
        img.src = url;
        img.setAttribute('data-broken-on-error', '');
        el.appendChild(img);
        return el;
      }

      // Avatar, name and email, the role, then the ⋯ menu of the rest: each in its own column.
      // Your own row has no menu, and its role is words, as you cannot change your own.
      function buildRow(user) {
        var own = user.username === currentUser;
        var row = make('div', 'usr-row');
        row.dataset.userId = user.id;
        row.appendChild(avatar(user));

        var meta = make('div', 'usr-meta');
        var name = make('div', 'usr-name');
        var named = make('span', 'usr-name-txt', user.username);
        named.title = user.username;
        name.appendChild(named);
        if (own) name.appendChild(make('span', 'you-pill', 'You'));
        meta.appendChild(name);
        // Beside the name, or on a phone at the head of the email's line.
        var plex = user.plex_linked_at ? buildPlex(user) : null;
        if (plex) meta.appendChild(plex);
        var sub = make('div', 'usr-sub');
        paintSub(user, sub);
        meta.appendChild(sub);
        var chips = make('div', 'usr-chips');
        paintChips(user, chips);
        meta.appendChild(chips);
        row.appendChild(meta);

        if (own) {
          row.appendChild(make('span', 'usr-role', isAdmin(user) ? 'Admin' : 'Viewer'));
          return row;
        }
        row.appendChild(buildRole(user).wrap);

        var dots = make('button', 'usr-more-btn');
        dots.dataset.userAction = 'more';
        dots.setAttribute('aria-label', 'Actions for ' + user.username);
        dots.appendChild(MM.dom.icon('i-ellipsis'));
        var more = buildMenu(dots, 'Actions for ' + user.username);
        more.wrap.classList.add('usr-more');
        row.appendChild(more.wrap);
        var temp = buildTempPassword(user, more.btn);
        var email = buildEmailForm(user, more.btn, sub, chips);
        row.appendChild(email.form);
        row.appendChild(temp.panel);
        more.add('email', 'i-envelope', user.email ? 'Change email' : 'Add email', email.open);
        more.add('reset', 'i-lock', 'Reset password', function () { resetFlow(user, more.btn, temp); });
        if (plex) {
          var unlink = more.add('unlink', 'i-plug', 'Unlink Plex', function () {
            unlinkFlow(user, plex, more.btn, function () { unlink.remove(); });
          });
        }
        more.sep();
        more.add('delete', 'i-trash-can', 'Delete user', function () { deleteUserFlow(user, row, more.btn); }, true);
        return row;
      }

      function isAdmin(user) { return user.role !== 'viewer'; }

      // The email shortens first, so the date stays on the line beside it.
      function paintSub(user, sub) {
        var joined = new Date(user.created_at || NaN);
        sub.replaceChildren();
        var email = make('span', 'usr-addr', user.email || 'No email');
        if (user.email) email.title = user.email;
        sub.appendChild(email);
        if (!isNaN(joined)) sub.appendChild(make('span', 'usr-joined', ' · joined ' + MM.dom.day(joined)));
      }

      // What this person gets by email, read-only: people choose on their own Profile.
      function paintChips(user, box) {
        box.replaceChildren();
        if (!user.email) return;
        if (user.notify_weekly) box.appendChild(make('span', 'usr-chip', 'Weekly email'));
        if (user.notify_ready || user.notify_updates) box.appendChild(make('span', 'usr-chip', 'Requests'));
        if (!box.children.length) box.appendChild(make('span', 'usr-chip is-off', 'Emails off'));
      }

      // A badge; your own account is unlinked on Profile, anyone else's from their menu.
      function buildPlex(user) {
        var linked = new Date(user.plex_linked_at);
        var words = isNaN(linked) ? 'Plex linked' : 'Plex linked ' + MM.dom.day(linked);
        var el = make('span', 'usr-plex');
        el.title = words;
        el.appendChild(MM.dom.icon('i-plug'));
        el.appendChild(document.createTextNode('Plex'));
        el.appendChild(make('span', 'sr-only', words.slice(4)));
        return el;
      }

      // A button and the menu under it: the role, and the ⋯ of the rest. One menu is open at a time;
      // arrow keys, Home and End move through it, and Escape, Tab, a choice or a press elsewhere shuts it.
      var openMenu = null;

      function shutMenu(refocus) {
        var m = openMenu;
        if (!m) return;
        openMenu = null;
        var had = MM.dom.focusStillIn(m.menu);
        m.btn.setAttribute('aria-expanded', 'false');
        m.menu.classList.remove('is-open');
        if (refocus || had) m.btn.focus({ preventScroll: true });
        clearTimeout(m.hiding);
        m.hiding = setTimeout(function () { if (openMenu !== m) m.menu.hidden = true; }, reducedMotion() ? 0 : MENU_FADE_MS);
      }

      // Under its button, or over it where the room is: the section scrolls, and a menu past its end would be cut off.
      function placeMenu(m) {
        var box = m.btn.closest('.stx__body');
        var edge = box ? box.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
        var at = m.btn.getBoundingClientRect();
        var tall = m.menu.offsetHeight + 12;
        var below = edge.bottom - at.bottom, above = at.top - edge.top;
        m.wrap.classList.toggle('is-above', below < tall && above > below);
      }

      function items(m) {
        return Array.prototype.slice.call(m.menu.querySelectorAll('.usr-menu-item'));
      }

      function openTheMenu(m) {
        if (isBusy(m.btn)) return;
        shutMenu(false);
        openMenu = m;
        clearTimeout(m.hiding);
        m.menu.hidden = false;
        placeMenu(m);
        void m.menu.offsetWidth;
        m.menu.classList.add('is-open');
        m.btn.setAttribute('aria-expanded', 'true');
        var list = items(m);
        var chosen = list.filter(function (i) { return i.getAttribute('aria-checked') === 'true'; })[0];
        (chosen || list[0]).focus({ preventScroll: true });
      }

      document.addEventListener('click', function (e) {
        if (openMenu && !openMenu.wrap.contains(e.target)) shutMenu(false);
      });

      var menus = 0;

      // *btn* opens the menu, named *label*; `add` puts in its choices, each with what it runs.
      function buildMenu(btn, label) {
        var wrap = make('div', 'usr-pop');
        btn.type = 'button';
        btn.setAttribute('aria-haspopup', 'menu');
        btn.setAttribute('aria-expanded', 'false');
        var menu = make('div', 'usr-menu');
        menu.id = 'user-menu-' + (++menus);
        menu.setAttribute('role', 'menu');
        menu.setAttribute('aria-label', label);
        menu.hidden = true;
        btn.setAttribute('aria-controls', menu.id);
        wrap.appendChild(btn);
        wrap.appendChild(menu);
        var m = { wrap: wrap, btn: btn, menu: menu };
        var runs = {};

        btn.addEventListener('click', function () {
          if (openMenu === m) shutMenu(true); else openTheMenu(m);
        });
        btn.addEventListener('keydown', function (e) {
          if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && openMenu !== m) {
            e.preventDefault();
            openTheMenu(m);
            var list = items(m);
            if (e.key === 'ArrowUp' && openMenu === m) list[list.length - 1].focus({ preventScroll: true });
          }
        });
        menu.addEventListener('click', function (e) {
          var item = e.target.closest('.usr-menu-item');
          if (!item) return;
          shutMenu(true);
          runs[item.dataset.userAction]();
        });
        menu.addEventListener('keydown', function (e) {
          if (e.key === 'Escape') { e.preventDefault(); shutMenu(true); return; }
          // Back on the button, so Tab goes on from there.
          if (e.key === 'Tab') { shutMenu(true); return; }
          var list = items(m);
          var i = list.indexOf(document.activeElement);
          var to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: list.length - 1 }[e.key];
          if (to === undefined) return;
          e.preventDefault();
          list[(to + list.length) % list.length].focus({ preventScroll: true });
        });

        m.add = function (action, icon, label, run, danger) {
          var item = make('button', 'usr-menu-item' + (danger ? ' is-danger' : ''));
          item.type = 'button';
          item.tabIndex = -1;
          item.setAttribute('role', 'menuitem');
          item.dataset.userAction = action;
          item.appendChild(MM.dom.icon(icon));
          item.appendChild(document.createTextNode(label));
          runs[action] = run;
          menu.appendChild(item);
          return item;
        };
        m.sep = function () {
          var line = make('div', 'usr-menu-sep');
          line.setAttribute('role', 'separator');
          menu.appendChild(line);
        };
        return m;
      }

      // The menu's button stands for the row's actions once its menu has shut: it keeps the focus,
      // and while one is under way it is dimmed and says what it is doing.
      function working(btn, user, words) {
        setBusy(btn, !!words);
        btn.setAttribute('aria-label', (words || 'Actions for') + ' ' + user.username);
      }

      function unlinkFlow(user, badge, btn, gone) {
        if (isBusy(btn)) return;
        holdFocus(btn);
        window.UIFeedback.confirm({
          title: 'Unlink ' + user.username + '’s Plex account?',
          body: 'The plays copied here and the recommendations made from them are deleted. They can link again.',
          confirmLabel: 'Unlink',
          confirmVariant: 'danger',
        }).then(function (ok) {
          if (!ok) return;
          working(btn, user, 'Unlinking the Plex account of');
          function unlinked() {
            working(btn, user, '');
            gone();
            rows.leave(badge, { fallback: btn });
            window.UIFeedback.success('Unlinked ' + user.username + '’s Plex account.');
          }
          MM.api.delete('/api/users/' + user.id + '/plex-link').then(unlinked, function (err) {
            // Already unlinked elsewhere.
            if (err && err.status === 404) { unlinked(); return; }
            var there = MM.dom.stillAt(btn, btn);
            working(btn, user, '');
            if (there) btn.focus({ preventScroll: true });
            window.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t unlink. Try again.'));
          });
        });
      }

      function buildEmailForm(user, opener, sub, chips) {
        function button(type, cls, text) {
          var el = make('button', 'btn btn--sm ' + cls, text);
          el.type = type;
          return el;
        }

        var form = make('form', 'inline-form setg-fold usr-email');
        form.id = 'user-email-' + user.id;
        form.noValidate = true;
        form.hidden = true;
        var inner = make('div', 'setg-fold-inner');
        var field = make('label', 'fld');
        field.appendChild(make('span', 'fld-lbl', 'Notification email'));
        var input = make('input', 'inp');
        input.type = 'email';
        input.autocomplete = 'off';
        input.setAttribute('inputmode', 'email');
        input.setAttribute('spellcheck', 'false');
        input.maxLength = 320;
        field.appendChild(input);
        field.appendChild(make('span', 'fld-sub', 'Emails for ' + user.username + ' go here. It can be changed, never removed.'));
        inner.appendChild(field);
        var actions = make('div', 'inline-form-actions');
        var cancel = button('button', 'btn--ghost', 'Cancel');
        var save = button('submit', 'btn--primary', 'Save email');
        var msg = make('span', 'inline-form-msg');
        msg.setAttribute('role', 'status');
        actions.appendChild(cancel);
        actions.appendChild(save);
        actions.appendChild(msg);
        inner.appendChild(actions);
        form.appendChild(inner);

        function say(text, tone) {
          msg.className = 'inline-form-msg' + (tone ? ' ' + tone : '');
          msg.textContent = text;
        }
        function toggle(open) {
          if (open) {
            input.value = user.email || '';
            say('');
            rows.openInView(form);
            input.focus();
            return;
          }
          if (MM.dom.focusStillIn(form)) opener.focus();
          rows.close(form);
        }

        cancel.addEventListener('click', function () {
          if (isBusy(save)) return;
          holdFocus(cancel, form);
          toggle(false);
        });
        form.addEventListener('keydown', function (e) {
          if (e.key !== 'Escape' || isBusy(save)) return;
          e.preventDefault();
          holdFocus(cancel, form);
          toggle(false);
        });
        form.addEventListener('input', function () { if (!isBusy(save)) say(''); });
        form.addEventListener('submit', function (e) {
          e.preventDefault();
          if (isBusy(save)) return;
          var email = input.value.trim();
          holdFocus(save, form);
          setBusy(save, true);
          say('Saving…');
          rows.reveal(msg);
          MM.reauth.run(function () {
            return MM.api.patch('/api/users/' + user.id + '/email', { email: email });
          }, YOURS).then(function (res) {
            setBusy(save, false);
            user.email = res.email;
            paintSub(user, sub);
            paintChips(user, chips);
            say('');
            toggle(false);
            window.UIFeedback.success(user.username + "'s email is now " + user.email);
          }).catch(function (err) {
            setBusy(save, false);
            if (err && err.error === 'reauth_cancelled') { say(''); return; }
            var there = MM.dom.stillAt(msg, form);
            say(MM.api.messageOf(err, 'Couldn’t save. Try again.'), 'err');
            if (there) MM.dom.refuse(input, msg);
          });
        });
        return {
          form: form,
          // From the menu: opens the form, or shuts it when it is open; not while it is saving.
          open: function () {
            if (isBusy(save)) return;
            toggle(!rows.isOpen(form));
          },
        };
      }

      /* The clipboard API needs a secure page; a Mediaman reached over plain http on a
         home network is not one, so fall back to a selected hidden textarea. */
      function copyText(text) {
        if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
        return new Promise(function (resolve, reject) {
          var ta = document.createElement('textarea');
          ta.value = text;
          ta.setAttribute('readonly', '');
          ta.className = 'sr-only';
          document.body.appendChild(ta);
          ta.select();
          var ok = false;
          try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
          ta.remove();
          if (ok) resolve(); else reject(new Error('copy failed'));
        });
      }

      // The temporary password, in the row of whose it is, until Done forgets it.
      function buildTempPassword(user, opener) {
        var panel = make('div', 'inline-form setg-fold usr-fold usr-temp');
        panel.id = 'user-temp-' + user.id;
        panel.hidden = true;
        var inner = make('div', 'setg-fold-inner');
        var field = make('label', 'fld');
        field.appendChild(make('span', 'fld-lbl', 'Temporary password for ' + user.username));
        var input = make('input', 'inp');
        input.type = 'text';
        input.readOnly = true;
        input.autocomplete = 'off';
        input.setAttribute('spellcheck', 'false');
        field.appendChild(input);
        field.appendChild(make('span', 'fld-sub', 'Shown only now. Give it to ' + user.username +
          ': they are signed out everywhere and choose their own at the next sign-in.'));
        inner.appendChild(field);
        var actions = make('div', 'inline-form-actions');
        var copy = make('button', 'btn btn--sm btn--primary', 'Copy');
        copy.type = 'button';
        var done = make('button', 'btn btn--sm btn--ghost', 'Done');
        done.type = 'button';
        actions.appendChild(copy);
        actions.appendChild(done);
        inner.appendChild(actions);
        panel.appendChild(inner);

        function shut() {
          if (MM.dom.focusStillIn(panel)) opener.focus();
          input.value = '';
          rows.close(panel);
        }
        copy.addEventListener('click', function () {
          copyText(input.value).then(function () {
            window.UIFeedback.success('Copied the temporary password.');
          }, function () {
            input.focus();
            input.select();
            window.UIFeedback.error('Couldn’t copy. Select it and copy it yourself.');
          });
        });
        done.addEventListener('click', function () { holdFocus(done, panel); shut(); });
        panel.addEventListener('keydown', function (e) {
          if (e.key !== 'Escape') return;
          e.preventDefault();
          shut();
        });
        return {
          panel: panel,
          show: function (password) {
            input.value = password;
            rows.openInView(panel);
            input.focus();
            input.select();
          },
        };
      }

      function resetFlow(user, btn, temp) {
        if (isBusy(btn)) return;
        holdFocus(btn);
        window.UIFeedback.confirm({
          title: 'Reset ' + user.username + '’s password?',
          body: 'mediaman makes a temporary password for you to give them, and signs them out everywhere. They choose their own at the next sign-in.',
          confirmLabel: 'Reset password',
          confirmVariant: 'danger',
        }).then(function (ok) {
          if (!ok) return;
          working(btn, user, 'Resetting the password of');
          MM.reauth.run(function () {
            return MM.api.post('/api/users/' + user.id + '/reset-password', {});
          }, {
            title: YOURS.title,
            descText: 'Enter your password to reset ' + user.username + '’s password.',
            confirmLabel: 'Confirm & reset',
            confirmVariant: 'danger',
          }).then(function (res) {
            working(btn, user, '');
            temp.show(res.password);
          }).catch(function (err) {
            var there = MM.dom.stillAt(btn, btn);
            working(btn, user, '');
            if (there) btn.focus({ preventScroll: true });
            if (err && err.error === 'reauth_cancelled') return;
            window.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t reset the password'));
          });
        });
      }

      var ROLES = [['viewer', 'Viewer'], ['admin', 'Admin']];

      // A pill that says the role and opens the choice of it.
      function buildRole(user) {
        var btn = make('button', 'usr-role');
        btn.dataset.userAction = 'role';
        var words = make('span', 'usr-role-txt');
        btn.appendChild(words);
        btn.appendChild(MM.dom.icon('i-chevron-down'));
        var m = buildMenu(btn, 'Role of ' + user.username);
        m.words = words;
        ROLES.forEach(function (choice) {
          var item = m.add(choice[0], 'i-check', choice[1], function () { changeRoleFlow(user, m, choice[0]); });
          item.setAttribute('role', 'menuitemradio');
        });
        paintRole(user.username, m, isAdmin(user) ? 'admin' : 'viewer');
        return m;
      }

      // The accessible name starts with the words on the pill.
      function paintRole(username, m, role) {
        var label = role === 'admin' ? 'Admin' : 'Viewer';
        m.words.textContent = label;
        m.btn.classList.toggle('is-admin', role === 'admin');
        m.btn.setAttribute('aria-label', label + ': role of ' + username);
        items(m).forEach(function (item) {
          item.setAttribute('aria-checked', item.dataset.userAction === role ? 'true' : 'false');
        });
      }

      // Not `disabled`: that would drop the focus, which the password dialog returns to its button.
      function isBusy(btn) { return btn.getAttribute('aria-disabled') === 'true'; }
      function setBusy(btn, busy) {
        if (busy) btn.setAttribute('aria-disabled', 'true'); else btn.removeAttribute('aria-disabled');
      }

      // The choice shows at once; refused or cancelled, it goes back to the role the user has.
      function changeRoleFlow(user, m, role) {
        var btn = m.btn;
        if (isBusy(btn) || role === (isAdmin(user) ? 'admin' : 'viewer')) return;
        holdFocus(btn);
        setBusy(btn, true);
        paintRole(user.username, m, role);
        MM.reauth.run(function () {
          return MM.api.patch('/api/users/' + user.id + '/role', { role: role });
        }, YOURS).then(function () {
          user.role = role;
          window.UIFeedback.success(user.username + ' is now ' + (role === 'admin' ? 'an admin' : 'a viewer'));
        }, function (err) {
          if (err && err.error === 'reauth_cancelled') return;
          window.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t change role'));
        }).then(function () {
          var there = MM.dom.stillAt(btn, btn);
          setBusy(btn, false);
          paintRole(user.username, m, isAdmin(user) ? 'admin' : 'viewer');
          if (there) btn.focus({ preventScroll: true });
        });
      }

      // Delete user
      //
      // Two-step UX: a destructive-confirm dialog, then the centred
      // reauth modal opened transparently by MM.reauth.run when the
      // DELETE returns 403 reauth_required.
      function deleteUserFlow(user, row, btn) {
        if (isBusy(btn)) return;
        holdFocus(btn);
        window.UIFeedback.confirm({
          title: 'Delete ' + user.username + '?',
          body: 'This can’t be undone. They will be signed out everywhere.',
          confirmLabel: 'Delete user',
          confirmVariant: 'danger',
        }).then(function (ok) {
          if (!ok) return;
          working(btn, user, 'Deleting');
          MM.reauth.run(function () {
            return MM.api.delete('/api/users/' + user.id);
          }, {
            title: YOURS.title,
            descText: 'Enter your password to delete ' + user.username + '.',
            confirmLabel: 'Confirm & delete',
            confirmVariant: 'danger',
          }).then(function () {
            rows.leave(row, {
              focusSelector: '[data-user-action="more"]',
              fallback: btnAddUser,
            });
            window.UIFeedback.success('Deleted ' + user.username);
          }).catch(function (err) {
            var there = MM.dom.stillAt(btn, btn);
            working(btn, user, '');
            if (there) btn.focus({ preventScroll: true });
            if (err && err.error === 'reauth_cancelled') return;
            window.UIFeedback.error(
              MM.api.messageOf(err, 'Couldn’t delete user')
            );
          });
        });
      }

      var addUserFold      = document.getElementById('add-user-fold');
      var addUserForm      = document.getElementById('add-user-form');
      var btnAddUser       = document.getElementById('btn-add-user');
      var btnSubmitAddUser = document.getElementById('btn-submit-add-user');
      var addUserLive      = document.getElementById('add-user-live');
      var nameInput        = document.getElementById('new-username');
      var pw = null;

      var roleSwitch = document.getElementById('new-user-role');
      function selectedRole() {
        var on = roleSwitch && roleSwitch.querySelector('.fpill.on');
        return on ? on.dataset.role : 'viewer';
      }
      function selectRole(role) {
        if (!roleSwitch) return;
        roleSwitch.querySelectorAll('.fpill').forEach(function (b) {
          var active = b.dataset.role === role;
          b.classList.toggle('on', active);
          b.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
      }
      if (roleSwitch) roleSwitch.addEventListener('click', function (e) {
        var b = e.target.closest('.fpill');
        if (b) selectRole(b.dataset.role);
      });

      function paintAddToggle(open) {
        if (btnAddUser) btnAddUser.setAttribute('aria-expanded', open ? 'true' : 'false');
      }
      if (btnAddUser && addUserFold) {
        btnAddUser.setAttribute('aria-controls', addUserFold.id);
        paintAddToggle(false);
      }

      // Closing folds the form away first and resets it once it is out of sight.
      function toggleAddUser(wantOpen, closed) {
        paintAddToggle(wantOpen);
        if (wantOpen) {
          rows.openInView(addUserFold);
          nameInput.focus({ preventScroll: true });
          return;
        }
        rows.close(addUserFold, function () {
          if (closed) closed();
          pw.reset();
          selectRole('viewer');
        });
      }
      function shutAddUser() {
        toggleAddUser(false);
        btnAddUser.focus();
      }

      // Without its script, the list still works.
      if (addUserForm && !MM.password) btnAddUser.disabled = true;
      if (addUserForm && MM.password) {
        pw = MM.password.form(addUserForm, {
          whose: 'their',
          username: function () { return nameInput.value; },
          before: function () {
            if (nameInput.value.trim().length >= 3) return true;
            pw.refuse(nameInput, 'Username must be at least 3 characters.');
            return false;
          },
          send: createUser,
        });
        // A form that is sending cannot be closed or reset from its own buttons.
        btnAddUser.addEventListener('click', function () {
          if (pw.isBusy()) return;
          holdFocus(btnAddUser);
          toggleAddUser(!rows.isOpen(addUserFold));
        });
        pw.cancel.addEventListener('click', function () { if (!pw.isBusy()) shutAddUser(); });
        addUserForm.addEventListener('keydown', function (e) {
          if (e.key !== 'Escape' || pw.isBusy()) return;
          e.preventDefault();
          shutAddUser();
        });
      }

      function createUser(values) {
        var username = nameInput.value.trim();
        holdFocus(btnSubmitAddUser, addUserForm);
        rows.reveal(btnSubmitAddUser);
        MM.reauth.run(function () {
          return MM.api.post('/api/users', { username: username, password: values.pw, role: selectedRole() });
        }, YOURS).then(function () { created(username); }, function (err) { refused(values.pw, err); });
      }

      function created(username) {
        var words = username + ' changes this password at the first sign-in.';
        pw.forget();
        var listed = loadUsers().catch(function () { return null; });
        addUserLive.textContent = 'User created. ' + words;
        // The form stays busy until it has closed, so a second Enter cannot create twice.
        // The new row comes in only then, so the list does not jump under it.
        var closed = MM.password.celebrate(addUserForm.parentNode, addUserForm, 'User created', words).then(function (undo) {
          return new Promise(function (resolve) {
            setTimeout(function () {
              var hadFocus = MM.dom.focusStillIn(addUserFold);
              toggleAddUser(false, function () {
                undo();
                // Once the fold has finished the button's place is settled: bring it into view.
                if (hadFocus) rows.bringIntoView(btnAddUser);
                resolve();
              });
              if (hadFocus) btnAddUser.focus({ preventScroll: true });
            }, 2000);
          });
        });
        Promise.all([listed, closed]).then(function (done) {
          if (done[0]) appendNewUsers(done[0]); else showUsers();
        });
      }

      function refused(password, err) {
        pw.free();
        if (err && err.error === 'reauth_cancelled') return;
        var there = MM.dom.stillAt(btnSubmitAddUser, addUserForm);
        var text = MM.api.messageOf(err, 'Something went wrong. Try again.');
        if (err && err.issues && err.issues.length) {
          pw.refuseNew(password, text, err.issues, err.data && err.data.rules, !there);
        } else if (!err || !err.status || err.status === 429 || err.status >= 500) pw.refuseWhole(text, !there);
        else pw.refuse(nameInput, err.status === 409 ? 'That username is taken.' : text, !there);
      }

      showUsers();
    },
  };

})();
