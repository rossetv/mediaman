/**
 * panel/downloading/indexer.js — the page of one indexer and the one that adds one, and, as
 * D.fromProblem(v, problem), the lead that a problem makes on a page, its fix in it.
 *
 * A switch, the date and a limit save at once; the address, the key and the other texts wait for
 * their Save. The key is asked for in a dialog and checked before it is saved.
 *
 * Load after core.js; fix.js is used once a view is drawn.
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var W = MM.settings.downloadingWords;
  var C = MM.settings.downloadingConnect;
  var API = '/api/engine/downloading';
  var INDEXERS = '/api/engine/indexers';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var DATE_MS = 800; // a date is typed part by part

  var esc = D.esc;
  var el = MM.dom.el;

  function problems() { return (D.data && D.data.problems) || []; }
  function keyOf(p) { return p.code + '|' + p.about + '|' + p.id; }

  function rowOf(id) {
    return ((D.data && D.data.indexers) || []).filter(function (i) { return i.id === id; })[0] || null;
  }

  function number(n) { return Number(n).toLocaleString('en-GB'); }

  function short(name) { return name.length > 40 ? name.slice(0, 38) + '…' : name; }

  /* ── The lead a problem makes ── */

  /* The fix's field: resolves with why the value was not taken, or with nothing. */
  function send(p, form, value) {
    var sent;
    if (form.save === 'mapping') {
      sent = MM.reauth.run(function () {
        return MM.api.post('/api/engine/path-mappings', { client_id: D.data.nzbget.id, remote_prefix: p.path, local_prefix: value });
      }, form.confirm).then(function () {
        return MM.api.post(API + '/check', { what: 'nzbget' }).catch(function () {}).then(function () { return D.reload(); });
      }).then(function () { return ''; }, function (err) {
        if (err && err.error === 'not_a_folder') return 'mediaman can’t find that folder. Check the path, and that mediaman can open it.';
        throw err;
      });
    } else {
      var request;
      if (form.save === 'indexer_url') {
        // A site that has nothing at its path is told the whole address, path and all.
        var whole = p.what === 'path' && C.split(value, true);
        request = C.indexer(whole ? { id: p.id, address: whole.base_url, key: whole.api_key, path: whole.api_path || '/api' }
          : { id: p.id, address: value }, D.data);
      } else if (form.save === 'indexer_key') {
        request = C.indexer({ id: p.id, key: value }, D.data);
      } else {
        request = C.nzbget(form.save === 'nzbget_url' ? { url: value } : { password: value }, D.data);
      }
      sent = request.then(function (result) {
        // Nothing was saved: the server or the field's own check refused it.
        if (result.id === null) return result.text;
        if (!result.checked) MM.parts.say(result.text, { error: true });
        D.paint(result.data);
        // Saved and never checked: what was found wrong before says nothing of the new value.
        return result.checked ? '' : null;
      });
    }
    return sent.then(function (refused) {
      if (refused === null) return '';
      if (refused) return refused;
      var still = problems().filter(function (q) {
        if (q.about !== p.about || q.id !== p.id || !asksFor(q, p.path)) return false;
        var now = W.problem(q, D.data).form;
        return !!now && now.field === form.field;
      })[0];
      return still ? W.problem(still, D.data).form.again : '';
    });
  }

  /* Whether *q* still concerns the folder *path*; another folder's trouble is no refusal. */
  function asksFor(q, path) {
    return q.path === path || (q.folders || []).some(function (f) { return f[1] === path; });
  }

  D.fromProblem = function (v, p) {
    var words = W.problem(p, D.data);
    var form = words.form;
    return {
      key: form ? [p.about, p.id, form.field, form.label].join('|') : keyOf(p),
      tone: W.tone(p),
      title: words.title,
      text: [words.text, words.todo],
      form: form && {
        id: 'dl-fix-' + v.name + '-' + v.arg, field: form.field, label: form.label, value: form.value,
        help: form.help, submit: form.submit,
        scheme: form.save === 'nzbget_url' ? 'http' : form.save === 'indexer_url' ? 'https' : null,
        send: function (value) { return send(p, form, value); }
      },
      acts: words.acts.slice()
    };
  };

  /* ── One indexer ── */

  /* On its own page a problem need not name the indexer, unless what is left is no sentence:
     "Is used up for today". */
  function unnamed(title, name) {
    var cut = title.indexOf('… ');
    var from = title.indexOf(name + ' ') === 0 ? name.length + 1
      : cut > 0 && name.indexOf(title.slice(0, cut)) === 0 ? cut + 2 : 0;
    var rest = title.slice(from);
    return from && !/^(is|isn’t|has) /i.test(rest) ? rest.charAt(0).toUpperCase() + rest.slice(1) : title;
  }

  function answer(v, row) {
    var expiry = function (p) { return p.code === 'indexer_expiring' || p.code === 'indexer_expired' ? 1 : 0; };
    var mine = problems().filter(function (p) {
      // With none switched on, the first one is where to switch one on.
      return p.about === 'indexer' && (p.id === row.id || p.code === 'indexers_off' && D.data.indexers[0].id === row.id);
    }).sort(function (a, b) { return expiry(a) - expiry(b); });
    var test = { what: 'indexer', id: row.id };
    if (mine.length) {
      var a = D.fromProblem(v, mine[0]);
      a.title = unnamed(a.title, row.name);
      a.acts = a.acts.filter(function (act) {
        // Test stands beside the title, so a check of this indexer is not offered twice.
        return act[0] !== 'go:settings/downloading/indexer-new' && act[0] !== 'check:indexer:' + row.id;
      });
      a.test = test;
      return a;
    }
    if (!row.enabled) return { key: 'off', title: 'Switched off', text: ['Nothing is searched there.'] };
    if (!row.search_enabled && !row.rss_enabled) {
      return { key: 'unused', title: 'Never used', text: ['Searching and new releases are both off.'] };
    }
    if (row.state === 'new') {
      return { key: 'new', title: 'Not checked yet', text: ['mediaman has not asked it for anything.'], test: test };
    }
    var searched = row.searched_at ? 'Searched ' + W.ago(row.searched_at, D.data.now) +
      (row.rss_enabled && row.read_at ? ', new releases read ' + W.ago(row.read_at, D.data.now) : '') + '.' : 'Not searched yet.';
    return { key: 'ok', title: 'Working', text: [searched], test: test };
  }

  function reminder(row) {
    if (!D.data.email) {
      return ['Reminders need email. ', el('button', 'gl-link', 'Set it up', { type: 'button', 'data-you-go': 'settings/email' })];
    }
    var said = !row.enabled ? 'No reminder comes while it is switched off.'
      : row.expires_in !== null && row.expires_in < 0 ? 'No more mail comes after the date.'
      : row.expires_on ? 'You get a mail before it runs out.' : 'Add the date and you get a mail before it runs out.';
    return row.expires_on ? [said + ' ', D.link('Clear', 'clear-date')] : said;
  }

  /* A date half typed reads as empty, which would clear the saved one. */
  function badDate(input) {
    if (input.validity && input.validity.badInput) return 'That isn’t a whole date.';
    return input.value && input.value < '2000-01-01' ? 'Choose a date in this century.' : '';
  }

  function dateInput(value) {
    return el('input', 'inp', null, {
      type: 'date', min: '2000-01-01', max: '9999-12-31', 'aria-label': 'Paid until', 'data-f': 'exp', 'data-changes': '',
      value: value || ''
    });
  }

  function paidUntil(row, url) {
    var input = dateInput(row.expires_on);
    input.value = row.expires_on || '';
    var was = row.expires_on || null;
    var timer = null;
    function store() {
      clearTimeout(timer);
      var why = badDate(input);
      if (why) { D.refuse(input, why); return; }
      var next = input.value || null;
      input.removeAttribute('data-typed');
      if (next === was) return;
      var from = was;
      was = next;
      D.set(url, 'expires_on', next, from, { set: function (v) { was = v; input.value = v || ''; } }, function (data) {
        return (data.indexers.filter(function (i) { return i.id === row.id; })[0] || {}).expires_on || null;
      }, next ? 'Paid until ' + W.date(next) + '.' : 'No date.');
    }
    input.addEventListener('change', function () {
      clearTimeout(timer);
      timer = setTimeout(store, DATE_MS);
    });
    input.addEventListener('blur', function () { if (timer) store(); });
    return input;
  }

  function plainLimit(text) { return text.replace(/[,\s]/g, ''); }

  function badLimit(text) {
    var n = plainLimit(text);
    return n && !(/^\d{1,7}$/.test(n) && n >= 1 && n <= 1000000) ? 'A whole number, up to 1,000,000. Empty means no limit.' : '';
  }

  function limitInput(row, url, key, label) {
    var was = row[key] || null;
    var input = el('input', 'inp dl-num', null, {
      type: 'text', inputmode: 'numeric', placeholder: 'No limit', autocomplete: 'off', 'aria-label': label + ' a day, at most',
      'data-f': key, 'data-changes': ''
    });
    function show(n) { input.value = n ? number(n) : ''; }
    show(was);
    input.addEventListener('change', function () {
      var why = badLimit(input.value);
      if (why) { D.refuse(input, why); return; }
      var next = Number(plainLimit(input.value)) || null;
      show(next);
      input.removeAttribute('data-typed');
      if (next === was) return;
      var from = was;
      was = next;
      D.set(url, key, next, from, { set: function (v) { was = v; show(v); } }, function (data) {
        return (data.indexers.filter(function (i) { return i.id === row.id; })[0] || {})[key] || null;
      });
    });
    input.addEventListener('keydown', function (e) { if (e.key === 'Enter') input.blur(); });
    return input;
  }

  /* What the limits leave mediaman to do: under four searches a day, one by itself. */
  function limitNote(row) {
    var searches = row.daily_query_limit;
    if (searches && searches < 4) {
      return row.rss_enabled
        ? ' With so few searches, mediaman picks up new releases here once a day and searches only when you ask.'
        : ' With so few searches, mediaman searches here once a day by itself, and otherwise only when you ask.';
    }
    return searches || row.daily_grab_limit ? ' Half of each limit is kept for what people ask for.' : '';
  }

  function used(what, n, limit) {
    if (limit && n >= limit) {
      // Past a limit that was lowered today, "23 of 1" would read as nonsense.
      return 'Today’s ' + (limit === 1 ? '1 ' + (what === 'searches' ? 'search' : 'download') + ' is'
        : number(limit) + ' ' + what + ' are') + ' used up.';
    }
    return number(n) + (limit ? ' of ' + number(limit) : '') + ' today.';
  }

  /* What mediaman calls the indexer at *url* unless told otherwise. */
  function givenName(url, id) {
    return C.nameOf(url, D.data.indexers.filter(function (i) { return i.id !== id; }).map(function (i) { return i.name; }));
  }

  function categories(text) { return text ? text.split(',').map(Number) : []; }

  function badCategories(text) {
    return text && !/^\d{1,5}(\s*,\s*\d{1,5})*$/.test(text) ? 'Numbers only, with commas between: 2000, 5000.' : '';
  }

  function badPath(text) { return text && !/^\/[^\s?#]*$/.test(text) ? 'It starts with a slash, such as /api.' : ''; }

  /* A connection part is kept only once the indexer answers there. */
  function connection(row, control, typed) {
    var input = control.el.querySelector('input');
    var done = MM.parts.wait(control.el.querySelector('button'), 'Checking…');
    typed.id = row.id;
    C.indexer(typed, D.data).then(function (result) {
      done();
      if (result.id === null) { D.refuse(input, result.text); return; }
      input.removeAttribute('data-typed');
      if (!result.checked) MM.parts.say(result.text, { error: true });
      else MM.parts.say('Saved.');
      D.paint(result.data);
    }, function (err) {
      done();
      D.failed(err);
    });
  }

  /* A text of the record, saved by its own button. *wrong* says why it cannot be; *wire* turns it
     into what the server takes. */
  function text(row, url, key, f, label, value, o) {
    var control = D.field(f, label, value, function (typed) {
      typed = typed.trim();
      var input = control.el.querySelector('input');
      var why = o.wrong ? o.wrong(typed) : '';
      if (why) { D.refuse(input, why); return; }
      if (o.connect) { connection(row, control, o.connect(typed)); return; }
      input.removeAttribute('data-typed');
      var wire = o.wire ? o.wire(typed) : typed;
      var was = o.was;
      D.set(url, key, wire, was, { set: function () { control.set(value); } }, function (data) {
        return (data.indexers.filter(function (i) { return i.id === row.id; })[0] || {})[key];
      });
    });
    return control.el;
  }

  function askKey(row) {
    var url = INDEXERS + '/' + row.id;
    var lost = false;
    MM.panel.services.save({
      name: row.name,
      send: function (value) {
        return MM.api.put(url, { api_key: value }).then(D.reload, function (err) {
          if (err && err.error === 'not_working' && err.data.field === 'key' && /refuses your key/.test(err.data.message)) {
            throw new MM.api.APIError('auth_failed', err.data.message, err.status, null, err.data);
          }
          if (!err || !err.status || err.status >= 500) {
            lost = true;
            MM.parts.say('mediaman didn’t answer, so it may have the new key. Test it to be sure.', { error: true });
            return D.reload();
          }
          throw err;
        });
      }
    }, 'api_key', {
      title: row.has_key ? 'New API key' : 'API key',
      text: 'On your account page at the indexer.',
      label: 'API key'
    }).then(function (result) {
      if (result.saved && !lost) MM.parts.say('Saved.');
    });
  }

  /* What of the record the cards show: they are drawn again only when this changes. */
  function shownOf(row) {
    return JSON.stringify([row.name, row.base_url, row.api_path, row.categories, row.enabled, row.search_enabled,
      row.rss_enabled, row.has_key, row.expires_on, row.expires_in, row.daily_query_limit, row.daily_grab_limit, row.used, D.data.email]);
  }

  function cards(v, row) {
    var box = v.root.querySelector('[data-cards]');
    var url = INDEXERS + '/' + row.id;
    var fold = box.querySelector('.gl-fold');
    var open = !!fold && fold.classList.contains('is-open');
    var had = box.contains(document.activeElement) && document.activeElement.getAttribute('data-f');
    var key = el('button', 'gl-btn', row.has_key ? 'Replace' : 'Add', {
      type: 'button', 'data-changes': '', 'data-act': 'key', 'data-f': 'key',
      'aria-label': (row.has_key ? 'Replace the saved' : 'Add the') + ' API key'
    });
    var searched = 'As their site puts it. ' + used('searches', (row.used || {}).searches || 0, row.daily_query_limit) + limitNote(row);
    var more = D.box([
      D.row('Name', null, text(row, url, 'name', 'name', 'Name', row.name, {
        was: row.name,
        // Emptied, it goes back to the name taken from the address.
        wire: function (name) { return name || givenName(row.base_url, row.id); }
      })),
      D.row('Searches a day', searched, limitInput(row, url, 'daily_query_limit', 'Searches')),
      D.row('Downloads a day', used('downloads', (row.used || {}).downloads || 0, row.daily_grab_limit),
        limitInput(row, url, 'daily_grab_limit', 'Downloads')),
      D.row('Search it for what people ask for', null, D.toggle(url, 'search_enabled', 'Search it for what people ask for',
        row.search_enabled, read(row, 'search_enabled'))),
      D.row('Pick up its new releases', null, D.toggle(url, 'rss_enabled', 'Pick up its new releases',
        row.rss_enabled, read(row, 'rss_enabled'))),
      D.row('API path', null, text(row, url, 'api_path', 'path', 'API path', row.api_path, {
        wrong: function (path) { return path ? badPath(path) : 'It starts with a slash, such as /api.'; },
        connect: function (path) { return { path: path }; }
      })),
      D.row('Categories', 'Newznab numbers, with commas between.',
        text(row, url, 'categories', 'cats', 'Categories', (row.categories || []).join(', '), {
          was: row.categories || [], wrong: badCategories, wire: categories
        }))
    ]);
    var remove = el('div', 'dl-last', el('button', 'gl-btn gl-btn--delete', 'Remove this indexer',
      { type: 'button', 'data-changes': '', 'data-act': 'remove' }));
    box.replaceChildren.apply(box, [
      D.box([
        D.row('Use this indexer', null, D.toggle(url, 'enabled', 'Use this indexer', row.enabled, read(row, 'enabled'))),
        D.row('Paid until', reminder(row), paidUntil(row, url))
      ]),
      D.heading('Connection'),
      D.box([
        D.row('Address', null, text(row, url, 'base_url', 'url', 'Address', row.base_url, {
          wrong: function (address) { var parts = C.split(address); return C.badUrl(parts ? parts.base_url : address); },
          connect: function (address) { return { address: address }; }
        })),
        D.row('API key', row.has_key ? 'Saved' : 'Not set', key)
      ])
    ].concat(D.more([more, remove], open)));
    v.shownOf = shownOf(row);
    if (had) {
      var back = box.querySelector('[data-f="' + had + '"]');
      if (back) back.focus({ preventScroll: true });
    }
  }

  function read(row, key) {
    return function (data) { return (data.indexers.filter(function (i) { return i.id === row.id; })[0] || {})[key]; };
  }

  /* ── Adding one ── */

  function addHtml() {
    function label(f, text, attrs) {
      return '<label>' + text + '<input class="gl-field" data-f="' + f + '" autocomplete="off" autocapitalize="off" spellcheck="false" ' +
        'data-changes ' + attrs + '></label>';
    }
    return '<form data-add novalidate><div class="gl-lead"><p>The address and key are on your account page at the indexer.</p></div>' +
      '<div class="gl-group"><div class="dl-fields">' +
      label('url', 'Address', 'type="text" inputmode="url" placeholder="https://indexer.example.com"') +
      label('key', 'API key', 'type="password" aria-label="API key"') +
      label('name', 'Name, if you like', 'type="text" placeholder="Taken from the address"') +
      label('exp', 'Paid until, if you like', 'type="date" min="2000-01-01" max="9999-12-31"') +
      '</div></div><button type="button" class="gl-more" aria-expanded="false">More</button><div class="gl-fold" inert><div>' +
      '<div class="gl-group"><div class="dl-fields">' +
      label('path', 'API path', 'type="text" value="/api"') +
      label('cats', 'Categories', 'type="text" placeholder="The usual ones"') +
      '</div></div></div></div><div class="dl-foot"><button type="submit" class="gl-btn gl-btn--main" data-changes>Add and check</button>' +
      '</div></form>';
  }

  // The input of this page that each name of connect.js's and the server's stands for.
  var INPUTS = { address: 'url', key: 'key', path: 'path', name: 'name', categories: 'cats', expires_on: 'exp' };

  function add(v, form) {
    if (form.dlSending) return;
    var input = function (f) { return form.querySelector('[data-f="' + f + '"]'); };
    var typed = {};
    ['url', 'key', 'exp', 'name', 'path', 'cats'].forEach(function (f) { typed[f] = input(f).value.trim(); });
    var checks = [
      ['url', C.badUrl(typed.url.replace(/\?.*$/, ''))],
      ['key', typed.key || /apikey=/.test(typed.url) ? '' : 'Paste the key.'],
      ['exp', badDate(input('exp'))],
      ['path', badPath(typed.path)],
      ['cats', badCategories(typed.cats)]
    ];
    for (var i = 0; i < checks.length; i++) {
      if (checks[i][1]) { D.refuse(input(checks[i][0]), checks[i][1]); return; }
    }
    var more = {};
    if (form.dlNamed) more.name = typed.name;
    if (typed.exp) more.expires_on = typed.exp;
    if (typed.cats) more.categories = categories(typed.cats);
    form.dlSending = true;
    var fields = Array.prototype.slice.call(form.querySelectorAll('input'));
    fields.forEach(function (field) { field.readOnly = true; });
    var done = MM.parts.wait(form.querySelector('[type="submit"]'), 'Checking…');
    function over() {
      form.dlSending = false;
      fields.forEach(function (field) { field.readOnly = false; });
      done();
    }
    C.indexer({ address: typed.url, key: typed.key, path: typed.path, more: more }, D.data).then(function (result) {
      over();
      if (result.id === null) {
        D.refuse(input(INPUTS[result.field] || 'url'), result.text);
        return;
      }
      if (!result.checked) MM.parts.say(result.text, { error: true });
      var stayed = D.current() === v && MM.you.shown('downloads');
      D.paint(result.data);
      // Stepped away, or the panel shut, while it was checked: nothing is moved under them.
      if (!stayed) return;
      var row = rowOf(result.id);
      if (result.field) {
        MM.you.go('downloads/indexer-' + result.id, { replace: true });
        return;
      }
      MM.you.up();
      if (result.checked && row) MM.parts.say(row.name + ' is searched from now on.');
    }, function (err) {
      over();
      D.failed(err);
    });
  }

  /* The name offered follows the address until one is typed over it. */
  function offerName(form) {
    var input = function (f) { return form.querySelector('[data-f="' + f + '"]'); };
    function offer() {
      var url = input('url').value.trim();
      if (!form.dlNamed) input('name').value = url ? givenName(url) : '';
    }
    form.addEventListener('input', function (e) {
      var f = e.target.getAttribute('data-f');
      if (f === 'name') form.dlNamed = !!e.target.value.trim();
      else if (f === 'url') {
        // A whole API address put into the address falls into its parts.
        var got = C.split(e.target.value.trim());
        if (got && got.api_key) {
          e.target.value = got.base_url;
          input('key').value = got.api_key;
          if (got.api_path) input('path').value = got.api_path;
        }
        offer();
      }
    });
    // Left empty, it is filled again; an address typed without its scheme gets it.
    form.addEventListener('change', function (e) {
      var url = input('url');
      if (e.target === url && url.value.trim() && !/^[a-z]+:\/\//i.test(url.value.trim())) url.value = 'https://' + url.value.trim();
      offer();
    });
  }

  /* ── The view ── */

  function remove(row) {
    MM.parts.confirm({
      title: 'Remove ' + short(row.name) + '?',
      text: 'Nothing is searched there any more. What it already found stays.',
      ok: 'Remove', danger: true
    }).then(function (yes) {
      if (!yes) return;
      MM.reauth.run(function () {
        return MM.api.delete(INDEXERS + '/' + row.id).catch(function (err) {
          // Removed by someone else meanwhile: it is gone, as asked.
          if (err && err.status === 404) return null;
          throw err;
        });
      }, { what: 'remove it' }).then(function () {
        MM.you.up();
        // What has gone is not there to put back.
        MM.parts.say('Removed ' + short(row.name) + '.');
        return D.reload();
      }, D.failed);
    });
  }

  function renew(button, id) {
    var row = rowOf(id);
    if (!row) return;
    var from = row.expires_in < 0 ? D.data.today : row.expires_on;
    var rest = from.slice(4);
    var next = (Number(from.slice(0, 4)) + 1) + (rest === '-02-29' ? '-02-28' : rest);
    D.set(INDEXERS + '/' + id, 'expires_on', next, row.expires_on, null, read(row, 'expires_on'), 'Paid until ' + W.date(next) + '.');
  }

  function focusDate(v) {
    var input = v.root.querySelector('[data-f="exp"]');
    if (!input) return;
    input.scrollIntoView({ block: 'center' });
    input.focus({ preventScroll: true });
    // The calendar opens only on a press of its own.
    try { input.showPicker(); } catch (e) { /* the field has the focus */ }
  }

  D.register('indexer', {
    title: function (v) {
      var row = rowOf(Number(v.arg));
      return v.arg === 'new' ? 'Add an indexer' : row ? row.name : 'Indexer';
    },
    exists: function (v) { return v.arg === 'new' || !!rowOf(Number(v.arg)); },
    draw: function (v) {
      if (v.arg === 'new') {
        v.root.innerHTML = addHtml();
        var form = v.root.querySelector('[data-add]');
        offerName(form);
        MM.controls.eye(form.querySelector('[data-f="key"]'), 'API key');
        form.addEventListener('submit', function (e) {
          e.preventDefault();
          add(v, form);
        });
        return;
      }
      var row = rowOf(Number(v.arg));
      v.root.innerHTML = '<div data-own></div><div data-cards></div>';
      D.lead(v.root.querySelector('[data-own]'), answer(v, row));
      cards(v, row);
    },
    redraw: function (v) {
      if (v.arg === 'new') return;
      var row = rowOf(Number(v.arg));
      D.lead(v.root.querySelector('[data-own]'), answer(v, row));
      if (v.shownOf !== shownOf(row) && !D.typed(v.root.querySelector('[data-cards]'))) cards(v, row);
    },
    press: function (v, button) {
      var act = button.getAttribute('data-act');
      var row = rowOf(Number(v.arg));
      if (act === 'key') askKey(row);
      else if (act === 'remove') remove(row);
      else if (act.indexOf('renew:') === 0) renew(button, Number(act.split(':')[1]));
      else if (act.indexOf('date:') === 0) focusDate(v);
      else if (act === 'clear-date') {
        D.set(INDEXERS + '/' + row.id, 'expires_on', null, row.expires_on, null, read(row, 'expires_on'), 'No date.');
      }
    }
  });
})();
