/**
 * setup/indexer.js — the "Somewhere to search" part: an indexer's address and key, and the ones
 * already saved. connect.js names, saves and checks them, and words.js says what is wrong.
 *
 * Requires: setup/ui.js, setup/nzbget.js (unread), core/reauth.js,
 * settings/downloading/{words,connect}.js.
 */
(function () {
  'use strict';

  var setup = MM.setup, ui = setup.ui, esc = ui.esc;
  var API = '/api/engine/indexers';
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';
  /* The problems a field here puts right. The others pass, or are the site's own. */
  var FIELDS = { indexer_key: 'key', indexer_key_unreadable: 'key', indexer_address: 'address', indexer_never: 'address' };

  function words(p, data) { return MM.settings.downloadingWords.problem(p, data); }

  function fixable(data, id) {
    return (data.problems || []).filter(function (p) {
      return p.about === 'indexer' && FIELDS[p.code] && (id === undefined ? p.level === 'stop' : p.id === id);
    })[0];
  }

  function rowOf(data, id) { return data.indexers.filter(function (i) { return i.id === id; })[0]; }

  function start(ctx) {
    var data = ctx.downloading;
    if (!data) return 'unread';
    if (!data.indexers.length) return 'ask';
    /* With none that works, the row opens on what puts one right. */
    return fixable(data) ? 'fix' : 'done';
  }

  function say(form, why) { form.querySelector('.fs-bad').textContent = why; }

  /* Under its field, or under them all where it is about one that is not on show. */
  function refuse(form, name, why) {
    if (form.querySelector('[data-field="' + name + '"]')) ui.refuse(form, name, why);
    else say(form, why);
  }

  /* The form of a new indexer, or of *row*, a saved one. d: what the last try said of it. */
  function form(body, d, row) {
    var data = body.ctx.downloading;
    var problem = row && fixable(data, row.id);
    var field = d.field, why = d.text;
    if (!field && problem) {
      field = problem.what === 'path' ? 'path' : FIELDS[problem.code];
      why = words(problem, data).title + '. ' + words(problem, data).text;
    }
    var path = d.needsPath || field === 'path' || (row && row.api_path && row.api_path !== '/api');
    function box(o) {
      o.error = o.name === field ? why : '';
      return ui.field(o);
    }
    var pasted, forget, key = 'indexer ' + (row ? row.id : 'new');
    return {
      lead: row ? '' : 'An indexer is a search engine for downloads. You need an account with at least one. Some are free, most ask for a small fee.',
      html: box({ name: 'address', label: 'Its address', value: row ? row.base_url : '', placeholder: 'https://indexer.example',
        inputmode: 'url', help: 'The site you signed up at.' }) +
        box({ name: 'key', label: 'API key', type: 'password',
          help: row && row.has_key ? 'Saved. Leave it empty to keep it.' : 'On that site, look under your profile or “API”.' }) +
        (path ? box({ name: 'path', label: 'API path', value: paths[key] || (row && row.api_path) || '/api', mono: true,
          help: 'The indexer’s own help names it. It’s usually /api.' }) : '') +
        '<p class="fs-bad" role="alert"></p>',
      acts: '<button type="submit" class="btn btn--primary btn--lg">' + (row ? 'Save and check' : 'Add') + '</button>' +
        (data.indexers.length ? '<button type="button" class="btn btn--ghost btn--lg" data-go="done" data-dir="-1">Cancel</button>' : ''),
      wire: function (el) {
        var drop = ui.draft(el, key);
        forget = function () { drop(); delete paths[key]; };
        pasted = splits(el, key);
        var cancel = el.querySelector('[data-go]');
        if (cancel) cancel.addEventListener('click', forget);
      },
      submit: function (el, btn) { send(body, el, btn, row, pasted, forget); },
    };
  }

  /* The API path a pasted address had, by form: it may have no field to be kept in. */
  var paths = {};

  /* An API address pasted whole goes into its fields, so that its key is not left in plain sight.
     → a function giving the API path it had. */
  function splits(el, key) {
    var address = el.querySelector('[name="address"]');
    var path = paths[key] || '';
    function split(e) {
      var typed = address.value.trim();
      var parts = MM.settings.downloadingConnect.split(/^[a-z]+:\/\//i.test(typed) ? typed : 'https://' + typed);
      if (!parts) {
        if (e.type === 'input') path = paths[key] = '';
        return;
      }
      address.value = parts.base_url;
      el.querySelector('[name="key"]').value = parts.api_key;
      path = paths[key] = parts.api_path;
      var shown = el.querySelector('[name="path"]');
      if (shown && path) shown.value = path;
    }
    address.addEventListener('change', split);
    address.addEventListener('input', function (e) {
      if (e.inputType === 'insertFromPaste') split(e);
      else path = paths[key] = '';
    });
    return function () { return path; };
  }

  function send(body, el, btn, row, pasted, forget) {
    if (btn.disabled) return;
    var ctx = body.ctx, data = ctx.downloading;
    var secret = el.querySelector('[name="key"]');
    var shown = el.querySelector('[name="path"]');
    var typed = { address: ui.val(el, 'address'), key: ui.val(el, 'key'), path: shown ? ui.val(el, 'path') : pasted() };
    if (row) typed.id = row.id;
    if (!typed.address) { ui.refuse(el, 'address', 'Enter the indexer’s address.'); return; }
    if (!row && !typed.key && !/[?&]apikey=/i.test(typed.address)) { ui.refuse(el, 'key', 'Enter your API key.'); return; }
    var held = el.contains(document.activeElement), live = body.live(), undo = ui.busy(btn, 'Trying a search…');
    say(el, '');
    ctx.checking('indexer', MM.settings.downloadingConnect.indexer(typed, data).then(function (result) {
      var saved = result.id !== null;
      if (saved) {
        forget();
        secret.value = '';
        ctx.downloading = result.data;
      }
      if (result.field && !saved) {
        if (!live()) return;
        undo();
        // The path is what is wrong and has no field on show: draw the form again with one.
        if (result.needsPath && !shown) {
          body.go(row ? 'fix' : 'ask', { id: row && row.id, field: 'path', text: result.text, needsPath: true });
          return;
        }
        refuse(el, result.field, result.text);
        return;
      }
      if (!result.field) setup.lookFirst(ctx);
      if (!result.field && result.checked) {
        if (live()) body.done(rowOf(result.data, result.id).name + ' works');
        else return ctx.reload();
        return;
      }
      if (live()) {
        if (result.field) body.go('fix', { id: result.id, field: result.field, text: result.text, needsPath: result.needsPath });
        else body.go('done', { note: result.text });
        if (held) body.focus();
      }
      return ctx.reload();
    }).catch(function (err) {
      if (!live()) return;
      undo();
      if (!err || err.error !== 'reauth_cancelled') say(el, MM.api.messageOf(err, NO_ANSWER));
    }));
  }

  function done(body, d) {
    var ctx = body.ctx, data = ctx.downloading, W = MM.settings.downloadingWords;
    var lines = data.indexers.map(function (row) {
      var said = W.indexerLine(row, data);
      var bad = said[0] === 'bad' || said[0] === 'care';
      var off = said[0] === 'off';
      var press = off && !row.enabled ? ['on', 'Switch on'] : fixable(data, row.id) ? ['fix', 'Fix'] : null;
      return '<div class="fs-line">' + ui.mark(bad ? 'bad' : off ? 'wait' : 'ok') +
        '<span class="fs-line__t">' + esc(row.name) + '<small>' + esc(bad || off ? said[1] : W.host(row.base_url)) + '</small></span>' +
        (press ? '<button type="button" class="btn btn--secondary btn--lg" data-' + press[0] + '="' + row.id +
          '" aria-label="' + press[1] + ' ' + esc(row.name) + '">' + press[1] + '</button>' : '') +
        '<button type="button" class="fs-x" data-remove="' + row.id + '" aria-label="Remove ' + esc(row.name) + '">' +
        ui.icon('i-trash-can') + '</button></div>';
    });

    /* Draws the list again, or the empty form, once the read has the change. The pressed button is
       off meanwhile and loses the keyboard, so *held* says whether to put it back. */
    function changed(request, btn, held) {
      var live = body.live(), back = ui.keeper(btn);
      btn.disabled = true;
      return request.then(function () {
        return ctx.reload().catch(function () {}).then(function () {
          if (!live()) return;
          body.go(start(ctx) === 'ask' ? 'ask' : 'done');
          if (held) body.focus();
        });
      }, function (err) {
        btn.disabled = false;
        back();
        if (!err || err.error !== 'reauth_cancelled') window.UIFeedback.error(MM.api.messageOf(err, NO_ANSWER));
      });
    }

    function on(el, what, fn) {
      el.querySelectorAll('[data-' + what + ']').forEach(function (btn) {
        btn.addEventListener('click', function () { fn(rowOf(data, Number(btn.getAttribute('data-' + what))), btn); });
      });
    }

    return {
      html: (d.note ? ui.msg(esc(d.note), '', 'warn') : '') + '<div class="fs-list">' + lines.join('') + '</div>',
      acts: '<button type="button" class="btn btn--secondary btn--lg" data-go="ask" data-first>Add another</button>',
      wire: function (el) {
        on(el, 'fix', function (row) { body.go('fix', { id: row.id }, 1); });
        on(el, 'on', function (row, btn) {
          var held = btn === document.activeElement;
          changed(MM.reauth.run(function () { return MM.api.put(API + '/' + row.id, { enabled: true }); }, { title: 'Switch it on?' }), btn, held);
        });
        on(el, 'remove', function (row, btn) {
          var held = btn === document.activeElement;
          window.UIFeedback.confirm({
            title: 'Remove ' + row.name + '?',
            body: 'mediaman stops searching it. To add it again you need its key.',
            confirmLabel: 'Remove',
            confirmVariant: 'danger',
          }).then(function (yes) {
            if (!yes) return;
            changed(MM.api.delete(API + '/' + row.id).then(function () {
              window.UIFeedback.toast(row.name + ' removed', { variant: 'success' });
            }), btn, held);
          });
        });
      },
    };
  }

  setup.part('indexer', {
    start: start,
    stages: {
      ask: function (body, d) { return form(body, d, null); },
      fix: function (body, d) {
        var data = body.ctx.downloading;
        var problem = fixable(data);
        return form(body, d, rowOf(data, d.id === undefined ? problem && problem.id : d.id));
      },
      done: done,
      unread: function (body) { return setup.unread(body, start); },
    },
  });
})();
