/**
 * settings/downloading/nzbget.js — NZBGet's view: connecting it, or its connection and settings, a
 * second saved one, and removing it.
 *
 * Load after indexer.js, whose D.sub draws its answer, fields and presses.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  var C = MM.settings.downloadingConnect;
  var S = D.sub;
  var BASE = 'settings/downloading';
  var CLIENTS = '/api/engine/clients';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var WHY = 'Your password makes sure nobody else can change where your downloads go.';
  var PRIORITIES = [[-100, 'Last of all'], [-50, 'Later'], [0, 'In turn'], [50, 'Sooner'], [100, 'First of all']];
  // The input of this view that each name of connect.js's stands for.
  var INPUTS = { url: 'url', username: 'user', password: 'key' };

  var esc = D.esc;

  function ofNzbget(data) {
    return (data.problems || []).filter(function (p) { return p.about === 'nzbget' && p.level !== 'wait'; })[0];
  }

  function answer(v) {
    var client = D.data.nzbget;
    v.lead = null;
    if (!client) return null;
    if (!client.enabled) return { key: 'off', tone: 'off', title: 'Switched off', text: ['Nothing is sent to it.'] };
    if (S.refused(v)) return refused(v);
    var p = ofNzbget(D.data);
    if (p) {
      var a = S.fromProblem(v, p);
      a.acts = a.acts.filter(function (act) { return act[0] !== 'go:' + BASE + '/nzbget'; });
      return a;
    }
    var missing = (D.data.problems || []).filter(function (q) { return q.code === 'category_missing'; })[0];
    if (missing) return place(v, missing);
    var days = client.history_days;
    var kept = days ? 'it keeps its history for ' + D.plural(days, 'day') : '';
    return {
      key: v.fresh ? 'fresh' : 'ok', tone: 'ok', title: 'Working', side: ['check:nzbget', 'Check now'],
      text: [v.fresh ? 'Checked just now. The login is good' + (kept ? ' and ' + kept : '') + '.'
        : kept ? kept.charAt(0).toUpperCase() + kept.slice(1) + ', which mediaman needs.' : 'mediaman can reach it.']
    };
  }

  /* NZBGet has no category for a library: it is not "Working" until it has. */
  function place(v, p) {
    var a = S.fromProblem(v, p);
    if (D.data.nzbget.can_add_categories) a.text.push(S.restarts((p.kinds || []).length > 1));
    return a;
  }

  function refused(v) {
    var a = S.refusedAnswer(v, ': each library’s page has the name and folder to copy.');
    if (W.categories(v.refused.code).byHand) {
      a.acts = a.acts.concat(v.refused.kinds.map(function (kind) {
        return ['go:' + BASE + '/library-' + kind, 'Show ' + W.KINDS[kind], 'ghost'];
      }));
    }
    return a;
  }

  function field(v, f) { return v.body.querySelector('[data-f="' + f + '"]'); }

  function flds(inner) { return '<div class="dlgf-flds dlgf-flds--lead">' + inner + '</div>'; }

  function userField(value) {
    return S.field('dlgf-nzb-user', 'User name', S.input('dlgf-nzb-user', 'user', value, ' maxlength="200" placeholder="nzbget"'));
  }

  function urlField(value, help) {
    return S.field('dlgf-nzb-url', 'Address',
      S.input('dlgf-nzb-url', 'url', value, ' inputmode="url" placeholder="http://nzbget.example:6789"'), help);
  }

  function passwordField(saved, help) {
    return S.field('dlgf-nzb-key', 'Password', S.secret('dlgf-nzb-key', 'password', 'password', saved), help);
  }

  function pick(f, label, value) {
    var options = PRIORITIES.slice();
    // A number from elsewhere stays as it is until someone picks another.
    if (!options.some(function (o) { return o[0] === value; })) options.push([value, String(value)]);
    return '<select class="inp" data-f="' + f + '" aria-label="' + label + '">' + options.map(function (o) {
      return '<option value="' + o[0] + '"' + (o[0] === value ? ' selected' : '') + '>' + o[1] + '</option>';
    }).join('') + '</select>';
  }

  function cardsHtml(client) {
    return S.card('Connection', '', flds(urlField(client.url) + userField(client.username || '') + passwordField(client.has_password)), true) +
      S.card('', '', S.row('Send downloads to NZBGet', '', D.tog('enabled', client.enabled, 'Send downloads to NZBGet'))) +
      S.card('Order in NZBGet', 'When several downloads wait there.',
        S.row('What someone asked for', '', pick('first', 'What someone asked for', client.priority_user)) +
        S.row('Everything else', 'Upgrades, and what mediaman picks up by itself.', pick('rest', 'Everything else', client.priority_auto))) +
      '<div class="yo-group dlgf-folders"><button type="button" class="yo-row" data-you-go="settings/files/paths">' +
      '<span class="yo-row__label">Folders with two names<span class="yo-row__sub">Only when NZBGet and mediaman see the same folder under different paths.</span></span>' +
      '<span class="dlgf-count" data-count></span>' + D.ico('i-chevron-right', 'yo-row__chev') + '</button></div>' +
      '<button type="button" class="btn yo-wide-btn dlgf-remove" data-act="remove">Remove NZBGet</button>';
  }

  /* How many folders have two names, for the row that leads to them. */
  function folders(v) {
    var client = D.data.nzbget;
    MM.api.get('/api/engine/path-mappings').then(function (got) {
      var n = got.mappings.filter(function (m) { return m.client_id === client.id; }).length;
      var count = v.body.querySelector('[data-count]');
      v.folders = n ? D.plural(n, 'folder') : 'None';
      if (count) count.textContent = v.folders;
    }, function () { /* the row leads there without a number */ });
  }

  function shownOf(client) {
    return JSON.stringify([client.url, client.username, client.has_password, client.enabled, client.priority_user, client.priority_auto]);
  }

  function read(v) {
    var values = {};
    ['url', 'user', 'key', 'first', 'rest'].forEach(function (f) { values[f] = String(field(v, f).value).trim(); });
    values.enabled = v.body.querySelector('[data-tog="enabled"]').classList.contains('on');
    return values;
  }

  function refusal(message) { return new MM.api.APIError('invalid', message, 422, null, { message: message }); }

  function refuseUrl(v, value) {
    var why = C.badUrl(value);
    if (why) S.refuse(field(v, 'url'), why);
    return !!why;
  }

  function save(v, values) {
    var client = D.data.nzbget;
    var base = v.base;
    var changed = function (f) { return values[f] !== base[f]; };
    if (changed('url') && refuseUrl(v, values.url)) return false;

    var more = {};
    if (changed('enabled')) more.enabled = values.enabled;
    if (changed('first')) more.priority_user = Number(values.first);
    if (changed('rest')) more.priority_auto = Number(values.rest);
    var typed = { more: more };
    if (changed('url')) typed.url = values.url;
    if (changed('user')) typed.username = values.user;
    if (values.key) typed.password = values.key;

    var connection = 'url' in typed || 'username' in typed || 'password' in typed;
    if (!connection) {
      if (!Object.keys(more).length) return Promise.resolve();
      return D.act(function () { return MM.api.put(CLIENTS + '/' + client.id, more); }, { title: 'Save these settings?', descText: WHY })
        .then(function () {
          if (more.enabled) return function () { S.check(v, { what: 'nzbget' }); };
        });
    }

    v.checking = true;
    S.paint(v);
    return C.nzbget(typed, D.data).then(function (result) {
      v.checking = false;
      if (result.id === null) {
        S.paint(v);
        S.refuse(field(v, INPUTS[result.field] || 'url'), result.text);
        throw refusal(result.text);
      }
      v.fresh = result.checked;
      if (!result.checked) window.UIFeedback.error(result.text);
      return S.show(result.data).then(function () {
        return function () {
          S.paint(v);
          S.top(v);
        };
      });
    }, function (err) {
      v.checking = false;
      S.paint(v);
      throw err;
    });
  }

  function cards(v) {
    var client = D.data.nzbget;
    var box = v.body.querySelector('[data-cards]');
    var had = box.contains(document.activeElement) && document.activeElement.getAttribute('data-f');
    box.innerHTML = cardsHtml(client);
    v.shownOf = shownOf(client);
    var count = box.querySelector('[data-count]');
    count.textContent = v.folders || '';
    if (had) field(v, had).focus({ preventScroll: true });
    D.wireTog(box.querySelector('[data-tog]'), function () { v.changed(); });
    v.changed = D.edit(v, { read: function () { return read(v); }, save: function (values) { return save(v, values); } });
    v.base = read(v);
  }

  /* ── A second one ── */

  function second(v) {
    var box = v.body.querySelector('[data-second]');
    var other = D.data.second;
    var key = other ? other.id + ' ' + other.url : '';
    if (v.dropping || box.dlgKey === key) return;
    box.dlgKey = key;
    box.innerHTML = other ? '<div class="setg-card dlgf-spare"><div class="setg-row"><div><div class="setg-row-lbl">A second NZBGet was brought over</div>' +
      '<div class="setg-row-sub">' + esc(W.host(other.url)) + '. mediaman uses only one, and it’s not this one.</div></div>' +
      '<div class="dlgf-two"><button type="button" class="btn-test" data-act="spare-use">Use it instead</button>' +
      '<button type="button" class="btn-test" data-act="spare-drop">Remove</button></div>' +
      '<p class="fld-sub is-err setg-refused" role="alert" data-why hidden></p></div></div>' : '';
  }

  function underWay(n) {
    return D.plural(n, 'download') + (n === 1 ? ' is' : ' are') + ' under way in the NZBGet in use. Switch when ' +
      (n === 1 ? 'it is' : 'they are') + ' done.';
  }

  function swap(v, button) {
    var client = D.data.nzbget;
    var other = D.data.second;
    var line = v.body.querySelector('[data-second] [data-why]');
    function no(text) {
      line.textContent = text;
      line.hidden = false;
    }
    line.hidden = true;
    if (D.isDirty()) { no('Save or discard your changes first.'); return; }
    if (client.under_way) { no(underWay(client.under_way)); return; }
    v.busy = { act: 'spare-use' };
    button.setAttribute('aria-disabled', 'true');
    D.act(function () { return MM.api.post(CLIENTS + '/' + other.id + '/use', {}); }, {
      title: 'Use the other NZBGet?', descText: 'Your password makes sure nobody else can redirect your downloads.'
    }).then(function () {
      v.busy = null;
      S.check(v, { what: 'nzbget' });
      v.body.querySelector('[data-own] .dlg-now__t').focus({ preventScroll: true });
    }, function (err) {
      v.busy = null;
      button.setAttribute('aria-disabled', 'false');
      if (err && err.error === 'reauth_cancelled') return;
      no(err && err.error === 'under_way' ? underWay(err.data.count) : MM.api.messageOf(err, NO_ANSWER));
    });
  }

  /* A removal that was answered "no such thing" is done: someone else did it meanwhile. */
  function gone(err) {
    if (err && err.status === 404) return null;
    throw err;
  }

  function drop(v) {
    var other = D.data.second;
    window.UIFeedback.confirm({
      title: 'Remove the second NZBGet?',
      body: 'mediaman doesn’t use it. Its address and password go for good.',
      confirmLabel: 'Remove',
      confirmVariant: 'danger'
    }).then(function (yes) {
      if (!yes) return;
      v.dropping = true;
      D.act(function () { return MM.api.delete(CLIENTS + '/' + other.id).catch(gone); }, { title: 'Remove it?', descText: WHY }).then(function () {
        D.leave(v.body.querySelector('.dlgf-spare')).then(function () {
          v.dropping = false;
          second(v);
          v.body.querySelector('h2').focus({ preventScroll: true });
        });
      }, function (err) {
        v.dropping = false;
        S.failed(err);
      });
    });
  }

  function remove(v) {
    var client = D.data.nzbget;
    var other = D.data.second;
    var n = client.under_way;
    window.UIFeedback.confirm({
      title: 'Remove NZBGet?',
      body: (other ? 'The other one, ' + W.host(other.url) + ', stays saved. ' : 'Nothing can download until you connect one again. ') +
        (n ? D.plural(n, 'download') + ' there ' + (n === 1 ? 'is' : 'are') + ' no longer followed. ' : '') +
        'Its password and folder names go for good.',
      confirmLabel: 'Remove',
      confirmVariant: 'danger'
    }).then(function (yes) {
      if (!yes) return;
      v.removing = true;
      D.act(function () { return MM.api.delete(CLIENTS + '/' + client.id).catch(gone); }, { title: 'Remove it?', descText: WHY }).then(function () {
        D.drop();
        S.home('[data-you-go="' + BASE + '/nzbget"]');
      }, function (err) {
        v.removing = false;
        S.failed(err);
      });
    });
  }

  /* ── Connecting ── */

  function connectHtml() {
    return '<form data-connect novalidate>' + S.card('', '', flds(urlField('', 'What you type in a browser to open NZBGet.') +
      userField('') + passwordField(false, 'NZBGet’s main login. Its add-only one can’t do enough.')), true) +
      '<p class="fld-sub is-err dlgf-why" role="alert" data-form-why hidden></p>' +
      '<div class="dlg-acts dlgf-end"><button type="submit" class="btn btn--primary">Connect and check</button></div></form>';
  }

  function connect(v, form) {
    if (form.dlgSending) return;
    var typed = {};
    ['url', 'user', 'key'].forEach(function (f) { typed[f] = field(v, f).value.trim(); });
    if (typed.url && !/^[a-z]+:\/\//i.test(typed.url)) typed.url = 'http://' + typed.url;
    S.formWhy(form, '');
    if (refuseUrl(v, typed.url)) return;
    v.connecting = true;
    S.sending(form, true);
    function stop() {
      v.connecting = false;
      S.sending(form, false, 'Connect and check');
    }
    C.nzbget({ url: typed.url, username: typed.user, password: typed.key }, D.data).then(function (result) {
      if (result.id === null) {
        stop();
        S.refuse(field(v, INPUTS[result.field] || 'url'), result.text);
        return null;
      }
      if (!result.checked) window.UIFeedback.error(result.text);
      return S.show(result.data).then(function () {
        v.connecting = false;
        if (v.left || MM.you.shown && !MM.you.shown('settings')) return;
        if (!result.field && !result.text) {
          S.home('[data-you-go="' + BASE + '/nzbget"]', true);
          return;
        }
        build(v);
        MM.you.retitle();
        v.body.querySelector('[data-own] .dlg-now__t').focus({ preventScroll: true });
      });
    }).catch(function (err) {
      stop();
      if (err && err.error === 'reauth_cancelled') return;
      S.formWhy(form, MM.api.messageOf(err, NO_ANSWER));
    });
  }

  /* ── The view ── */

  /* The whole view, for the NZBGet there is, or to connect one. */
  function build(v) {
    var client = D.data.nzbget;
    v.id = client ? client.id : null;
    v.tried = {};
    v.said = null;
    v.refused = null;
    v.fresh = false;
    v.folders = '';
    v.body.innerHTML = '<div class="setg-block dlg dlgf">' + D.head(v, client ? '' : 'The program that does the downloading.') +
      (client ? '<div class="dlg-now dlgf-own" data-own hidden></div><div data-second></div>' : '') +
      '<div data-cards></div><p class="sr-only" role="status" data-say></p></div>';
    if (!client) {
      D.drop();
      v.changed = null;
      var box = v.body.querySelector('[data-cards]');
      box.innerHTML = connectHtml();
      var form = box.querySelector('[data-connect]');
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        connect(v, form);
      });
      return;
    }
    second(v);
    cards(v);
    S.paint(v);
    folders(v);
  }

  D.register('nzbget', {
    title: function () { return D.data.nzbget ? 'NZBGet' : 'Connect NZBGet'; },
    draw: function (v) {
      v.scheme = 'http';
      v.answer = function () { return answer(v); };
      v.press = function (verb, arg, button) {
        if (verb === 'spare-use') swap(v, button);
        else if (verb === 'spare-drop') drop(v);
        else if (verb === 'remove') remove(v);
      };
      S.wire(v);
      build(v);
    },
    redraw: function (v, why) {
      if (v.removing || v.connecting) return;
      var client = D.data.nzbget;
      if ((client ? client.id : null) !== v.id) { build(v); return; }
      if (!client) return;
      if (why === 'saved' || why === 'discard' || !D.isDirty() && v.shownOf !== shownOf(client)) cards(v);
      second(v);
      S.paint(v);
    },
    gone: function (v) { v.left = true; }
  });
})();
