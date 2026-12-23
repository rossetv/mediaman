/**
 * setup/nzbget.js — the Downloads part: NZBGet's login, then four checks, each with what puts it
 * right. mediaman adds its categories to NZBGet by itself, and the last check waits for that.
 * connect.js saves and checks, and words.js has the words for what is wrong, so setup says what
 * Settings says.
 *
 * Requires: setup/ui.js, core/reauth.js, settings/downloading/{words,connect}.js.
 */
(function () {
  'use strict';

  var setup = MM.setup, ui = setup.ui, esc = ui.esc;
  var API = '/api/engine/downloading';
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';
  var LOCAL = 'That means mediaman’s own container. Use this machine’s address on your network, such as 192.168.1.20.';
  var CHECKS = [['in', 'Signed in to NZBGet'], ['news', 'It has a news server'],
    ['keep', 'It remembers what it has downloaded'], ['cats', 'It has a folder for each library']];
  /* The field a failed sign-in is put right in. One that worked and stopped answering has none:
     what was typed is not at fault. */
  var SIGN_IN = { nzbget_never: 'url', nzbget_address: 'url', nzbget_login: 'password', nzbget_password_unreadable: 'password' };
  var STEP_MS = 250;
  /* How often NZBGet is looked at again while something is being set in it, or is to be put right. */
  var AGAIN_MS = 3000;

  function words(p, data) { return MM.settings.downloadingWords.problem(p, data); }

  /* What mediaman is setting in NZBGet, is still to set, or could not, though downloads go on. */
  function aside(data) {
    return (data.problems || []).filter(function (p) {
      return p.code === 'nzbget_renames' || p.code === 'category_missing' && p.level === 'wait';
    })[0];
  }

  function setting(data) {
    var p = aside(data);
    return !!p && p.what === 'setting';
  }

  /* Reads downloading again and again while the stage is drawn, until fn(data) says it is enough. */
  function follow(body, fn) {
    var ctx = body.ctx, live = body.live();
    function read() {
      if (document.hidden) { again(); return; }
      MM.api.get(API).then(function (data) {
        if (!live()) return;
        if (!fn(data)) again();
      }, function () { if (live()) again(); });
    }
    function again() { body.after(AGAIN_MS, MM.api.poll ? MM.api.poll(read) : read); }
    again();
  }

  /* What is wrong, under the check it fails. A limit that passes by itself, and a folder mediaman
     may not delete from, stop no download. */
  function found(data) {
    var out = { in: [], news: [], keep: [], cats: [] };
    (data.problems || []).forEach(function (p) {
      /* Only the next download proves a news server: no press here would settle it. */
      if (p.level === 'wait' || p.code === 'nzbget_renames' || p.code === 'may_not_delete' || p.code === 'nzbget_news_unproven') return;
      if (p.code === 'nzbget_no_news' || p.code === 'nzbget_news_server') out.news.push(p);
      else if (p.code === 'nzbget_no_history') out.keep.push(p);
      else if (p.about === 'nzbget') out.in.push(p);
      else if (p.about === 'library' || p.about === 'folder') out.cats.push(p);
    });
    return out;
  }

  /* The problems as far as a change in them is news. */
  function gist(data) {
    return JSON.stringify((data.problems || []).map(function (p) { return [p.code, p.level, p.what, p.kinds]; }));
  }

  function allWell(data) {
    var f = found(data);
    return CHECKS.every(function (c) { return !f[c[0]].length; });
  }

  function start(ctx) {
    var data = ctx.downloading;
    /* What came with the page and was never asked of NZBGet is no answer about it. */
    if (!data || data.checking) return 'unread';
    if (!data.nzbget) return 'ask';
    if (setting(data)) return 'checking';
    return allWell(data) ? 'done' : 'result';
  }

  function local(url) { return /^\s*(https?:\/\/)?(localhost|127\.)/i.test(url); }

  function say(form, why) { form.querySelector('.fs-bad').textContent = why; }

  function line(state, label, under) {
    return '<li class="is-' + state + '">' + ui.mark(state) + '<span>' + label + '</span>' +
      (under ? '<div class="fs-fix">' + under + '</div>' : '') + '</li>';
  }

  function list(lines) { return '<ul class="fs-checks">' + lines.join('') + '</ul>'; }

  function ask(body) {
    var data = body.ctx.downloading, client = data.nzbget;
    var wrong = client && found(data).in.filter(function (p) { return SIGN_IN[p.code]; })[0];
    var field = wrong && (wrong.code === 'nzbget_login' && wrong.what === 'add_only' ? 'username' : SIGN_IN[wrong.code]);
    var why = wrong ? words(wrong, data).title + '. ' + words(wrong, data).text : '';
    /* The page was opened by the machine's number, so NZBGet is most likely there too. */
    var here = window.location.hostname;
    var url = client ? client.url : /^(?!127\.)(\d+\.){3}\d+$/.test(here) ? 'http://' + here + ':6789' : '';
    function box(o) {
      o.error = o.name === field ? why : '';
      return ui.field(o);
    }
    var forget;
    return {
      lead: 'NZBGet does the downloading. mediaman tells it what to fetch, then files what arrives.',
      html: box({ name: 'url', label: 'NZBGet’s address', value: url, placeholder: 'http://192.168.1.20:6789', inputmode: 'url',
        help: 'This machine’s address, with NZBGet’s usual port. Change it if yours differs.' }) +
        '<div class="fld-row fs-two">' +
        box({ name: 'username', label: 'User name', value: client ? client.username : 'nzbget' }) +
        box({ name: 'password', label: 'Password', type: 'password',
          help: client && client.has_password ? 'Saved. Leave it empty to keep it.' : 'In NZBGet: Settings, Security.' }) +
        '</div><p class="fs-bad" role="alert"></p>' +
        (client ? '' : '<details class="fold-more"><summary>I don’t have NZBGet yet' + ui.icon('i-chevron-down') + '</summary><div class="fs-tell">' +
          '<p><b>An account with a Usenet provider.</b> The files come from there. It usually costs a small monthly fee.</p>' +
          '<p><b>NZBGet</b>, running beside mediaman. The install guide has the lines to add. In NZBGet, enter your provider’s details under Settings, News-servers.</p>' +
          '<a class="btn btn--secondary btn--lg" href="https://nzbget.com" target="_blank" rel="noreferrer noopener">Get NZBGet</a>' +
          '<p>Take your time. What you’ve done here stays.</p></div></details>'),
      acts: '<button type="submit" class="btn btn--primary btn--lg">Connect</button>' +
        (client ? '<button type="button" class="btn btn--ghost btn--lg" data-go="' + start(body.ctx) + '" data-dir="-1">Cancel</button>' : ''),
      wire: function (form) {
        var input = form.querySelector('[name="url"]');
        var help = form.querySelector('[data-field="url"] .fs-help');
        var usual = help.getAttribute('data-help');
        function hint() {
          var words = local(input.value) ? LOCAL : usual;
          help.setAttribute('data-help', words);
          if (!input.hasAttribute('aria-invalid')) help.textContent = words;
        }
        forget = ui.draft(form, 'nzbget');
        hint();
        input.addEventListener('input', hint);
        var cancel = form.querySelector('[data-go]');
        if (cancel) cancel.addEventListener('click', forget);
      },
      submit: function (form, btn) { connect(body, form, btn, forget); },
    };
  }

  function connect(body, form, btn, forget) {
    if (btn.disabled) return;
    var ctx = body.ctx, data = ctx.downloading;
    var secret = form.querySelector('[name="password"]');
    var typed = { url: ui.val(form, 'url'), username: ui.val(form, 'username'), password: secret.value };
    if (!typed.url) { ui.refuse(form, 'url', 'Enter NZBGet’s address.'); return; }
    if (!data.nzbget && !typed.password) { ui.refuse(form, 'password', 'Enter the password.'); return; }
    var held = form.contains(document.activeElement), live = body.live(), undo = ui.busy(btn, 'Connecting…');
    say(form, '');
    ctx.checking('nzbget', MM.settings.downloadingConnect.nzbget(typed, data).then(function (result) {
      if (result.id !== null) {
        forget();
        secret.value = '';
        ctx.downloading = result.data;
      }
      if (!live()) return ctx.reload();
      if (!result.field) {
        body.go('checking', { work: Promise.resolve(), note: result.checked ? '' : result.text });
        if (held) body.focus();
        return;
      }
      undo();
      ui.refuse(form, result.field, result.field === 'url' && local(typed.url) ? LOCAL : result.text);
      if (result.id !== null) return ctx.reload();
    }).catch(function (err) {
      if (!live()) return;
      undo();
      if (!err || err.error !== 'reauth_cancelled') say(form, MM.api.messageOf(err, NO_ANSWER));
    }));
  }

  /* One line at a time, as each is told; all at once where motion is not wanted. */
  function checking(body, d) {
    return {
      html: '<ul class="fs-checks" tabindex="-1" data-first aria-label="Checking NZBGet">' +
        CHECKS.map(function (c, i) { return line(i ? 'wait' : 'now', c[1]); }).join('') + '</ul>',
      wire: function (form) {
        var ctx = body.ctx, live = body.live(), rows = form.querySelectorAll('li');
        /* A check answers with the whole read, so nothing is asked a second time, and the row has it
           as soon as it stops saying it is checking. */
        var work = d.work || ctx.checking('nzbget', MM.api.post(API + '/check', { what: 'nzbget' }).then(function (answer) {
          if (answer && answer.problems) ctx.downloading = answer;
        }));

        function set(i, state) {
          rows[i].className = 'is-' + state;
          rows[i].innerHTML = ui.mark(state) + '<span>' + CHECKS[i][1] + '</span>';
        }

        function told(note) {
          var data = ctx.downloading;
          if (!data || !data.nzbget) { body.go(start(ctx)); return; }
          var f = found(data);
          var shut = f.in.some(function (p) { return p.code !== 'nzbget_paused'; });
          var i = 0, held = setting(data);
          (function next() {
            if (i === CHECKS.length) { finish(data, note); return; }
            var key = CHECKS[i][0];
            if (key === 'cats' && held) {
              set(i, 'now'); // the row's own line says what is being done
              follow(body, function (now) {
                if (setting(now)) return false;
                ctx.downloading = data = now;
                ctx.emit();
                f = found(data);
                held = false;
                next();
                return true;
              });
              return;
            }
            set(i, f[key].length ? 'bad' : shut && key !== 'in' ? 'wait' : 'ok');
            i += 1;
            if (ui.still()) { next(); return; }
            if (i < CHECKS.length) set(i, 'now');
            body.after(STEP_MS, next);
          })();
        }

        function finish(data, note) {
          var f = found(data);
          if (!allWell(data) || note) {
            var held = form.contains(document.activeElement);
            body.go('result', { note: note, again: d.again });
            if (held) body.focus();
            /* The rows and the first title hear of what is saved; a part that is connected has the
               page read for them. */
            ctx.reload().catch(function () {});
            return;
          }
          setup.lookFirst(ctx);
          body.after(STEP_MS, function () { body.done(['NZBGet is connected'].concat(data.nzbget.set || []).join('. ')); });
        }

        work.then(function () {
          if (live()) told(d.note || '');
        }, function (err) {
          if (live()) told(MM.api.messageOf(err, NO_ANSWER));
        });
      },
    };
  }

  /* The names and folders to type into NZBGet by hand, for each library it has no category for. */
  function byHand(data) {
    var missing = (data.libraries || []).filter(function (l) { return l.state === 'category_missing'; });
    return '<p>Settings, Categories. Add ' + (missing.length === 1 ? 'this one' : 'these') + ', then save and reload NZBGet:</p>' +
      missing.map(function (l) {
        return '<div class="fs-cat"><b>' + esc(MM.settings.downloadingWords.KINDS[l.kind]) + '</b><span>Name</span>' +
          ui.copy(l.category) + '<span>DestDir</span>' + ui.copy(l.dest_dir) + '</div>';
      }).join('');
  }

  function result(body, d) {
    var ctx = body.ctx, data = ctx.downloading, client = data.nzbget;
    var f = found(data);
    var shut = f.in.some(function (p) { return p.code !== 'nzbget_paused'; });
    var unseen = f.cats.filter(function (p) { return p.code === 'folder_unseen' && p.path; })[0];
    /* A fault of the folders, or of Plex, which they come from, is put right in the Plex row. */
    var unfiled = f.cats.length && !f.news.length && !f.keep.length &&
      f.cats.every(function (p) { return p.code === 'no_folders' || p.about === 'folder'; }) && f.cats[0];
    var missing = f.cats.some(function (p) { return p.code === 'category_missing'; });
    /* The other way round: a folder of ours that NZBGet does not have under our name for it. */
    var blind = !unseen && f.cats.filter(function (p) { return p.what === 'nzbget_blind' && p.path; })[0];
    var asks = unseen || blind;
    var mapping = unseen ? words(unseen, data).form : blind && {
      label: 'What NZBGet calls ' + blind.path, help: 'NZBGet looks for it before anything is set.',
      again: 'NZBGet doesn’t see that one either.', confirm: { title: 'Save this folder name?' }
    };

    function under(p, i) {
      var w = words(p, data);
      var out = '<p>' + (i ? '<b>' + esc(w.title) + '.</b> ' : '') + esc(w.text) + (w.todo && p !== blind ? ' ' + esc(w.todo) : '') + '</p>';
      if (p.code === 'nzbget_no_history') out += '<div class="fs-cat"><span>KeepHistory</span>' + ui.copy('30') + '</div>';
      if (p === asks) {
        out += '<div class="fs-map">' + ui.field({ name: 'path', label: esc(mapping.label), help: mapping.help, mono: true,
          error: d.again ? mapping.again : '' }) + '</div>';
      }
      return out;
    }

    var lines = CHECKS.map(function (c) {
      var problems = f[c[0]];
      if (!problems.length) return line(shut && c[0] !== 'in' ? 'wait' : 'ok', c[1]);
      return line('bad', esc(words(problems[0], data).title), problems.map(under).join(''));
    });

    var again = '<button type="button" class="btn btn--ghost btn--lg" data-go="checking">Check again</button>';
    var login = '<button type="button" class="btn btn--ghost btn--lg" data-go="ask">Change the login</button>';
    var sign = f.in[0];
    function primary(label) { return '<button type="submit" class="btn btn--primary btn--lg">' + label + '</button>'; }
    var press, acts;
    if (asks) {
      /* First of all, as nothing else saves what is typed for it. */
      acts = primary('Save and check') + again;
    } else if (sign && sign.code === 'nzbget_off') {
      press = ['Switching on…', 'Switch NZBGet on?', function () { return MM.api.put('/api/engine/clients/' + client.id, { enabled: true }); }];
      acts = primary('Switch it on') + login;
    } else if (sign && sign.code === 'nzbget_paused') {
      press = ['Resuming…', 'Resume NZBGet?', function () { return MM.api.post(API + '/resume', {}); }];
      acts = primary('Resume') + again;
    } else if (sign && SIGN_IN[sign.code]) {
      acts = '<button type="button" class="btn btn--primary btn--lg" data-go="ask">Change the login</button>' + again;
    } else if (!sign && unfiled) {
      var go = unfiled.code !== 'no_folders' ? 'Check its libraries' : unfiled.what === 'plex' ? 'Connect Plex' : 'Choose their folders';
      acts = '<button type="button" class="btn btn--primary btn--lg" data-plex data-first>' + go + '</button>';
    } else {
      acts = '<button type="button" class="btn btn--primary btn--lg" data-go="checking" data-first>Check again</button>' + login;
    }

    var forget;
    return {
      wire: function (form) {
        if (asks) forget = ui.draft(form, 'folder ' + asks.path);
        var plex = form.querySelector('[data-plex]');
        if (plex) plex.addEventListener('click', function () { ctx.show('plex'); });
        /* Put right in NZBGet, the part goes on without a press. A folder being typed is left alone. */
        if (!asks) {
          follow(body, function (now) {
            if (gist(now) === gist(data)) return false;
            var held = form.contains(document.activeElement);
            ctx.downloading = now;
            ctx.emit();
            body.go('checking', { work: Promise.resolve() });
            if (held) body.focus();
            return true;
          });
        }
      },
      html: (d.note ? ui.msg(esc(d.note), '', 'warn') : '') + list(lines) +
        (missing && !asks ? '<details class="fold-more"><summary>Add them by hand' + ui.icon('i-chevron-down') + '</summary><div class="fs-tell">' + byHand(data) + '</div></details>' : '') +
        '<p class="fs-bad" role="alert"></p>',
      acts: acts,
      submit: function (form, btn) {
        if (btn.disabled) return;
        var request = press && press[2], label = press && press[0], confirm = press && { title: press[1] };
        if (!press) {
          var value = ui.val(form, 'path');
          if (!/^(\/|[a-z]:)/i.test(value)) { ui.refuse(form, 'path', value ? 'Type the whole path, starting with a slash.' : 'Enter the folder.'); return; }
          label = 'Checking…';
          confirm = mapping.confirm;
          request = function () {
            return MM.api.post('/api/engine/path-mappings', 
              { client_id: client.id, remote_prefix: blind ? value : unseen.path, local_prefix: blind ? blind.path : value });
          };
        }
        var at = document.activeElement, held = form.contains(at), live = body.live(), undo = ui.busy(btn, label);
        /* A button held off keeps no keyboard: the checks do. */
        var checks = form.querySelector('.fs-checks');
        if (held) {
          checks.setAttribute('tabindex', '-1');
          checks.focus({ preventScroll: true });
        }
        say(form, '');
        MM.reauth.run(request, confirm).then(function () {
          if (!press) forget();
          if (!live()) return ctx.reload();
          body.go('checking', { again: !press });
          if (held) body.focus();
        }).catch(function (err) {
          if (!live()) return;
          var waited = document.activeElement === checks;
          undo();
          if (waited) at.focus({ preventScroll: true });
          if (err && err.error === 'reauth_cancelled') return;
          if (err && err.error === 'not_a_folder') ui.refuse(form, 'path', 'mediaman can’t find that folder. Check the path, and that mediaman can open it.');
          else say(form, MM.api.messageOf(err, NO_ANSWER));
        });
      },
    };
  }

  /* The read this part stands on did not come: nothing is known of what is saved. */
  setup.unread = function (body, startOf) {
    return {
      html: ui.msg('mediaman didn’t answer', 'Nothing was changed.'),
      acts: '<button type="submit" class="btn btn--primary btn--lg">Try again</button>',
      submit: function (form, btn) {
        if (btn.disabled) return;
        var live = body.live(), undo = ui.busy(btn, 'Trying…');
        body.ctx.reload().then(function () {
          if (live()) body.go(startOf(body.ctx));
        }).catch(function () { if (live()) undo(); });
      },
    };
  };

  setup.part('nzbget', {
    start: start,
    stages: {
      ask: ask,
      checking: checking,
      result: result,
      done: function (body) {
        var data = body.ctx.downloading, p = data && aside(data);
        var under = p ? words(p, data).text : (data && data.nzbget && data.nzbget.set) || '';
        return {
          html: list(CHECKS.map(function (c) {
            return c[0] === 'cats' && under ? line(p ? 'wait' : 'ok', c[1], '<p>' + esc(under) + '</p>') : line('ok', c[1]);
          })),
          acts: '<button type="button" class="btn btn--secondary btn--lg" data-go="checking" data-first>Check again</button>' +
            '<button type="button" class="btn btn--ghost btn--lg" data-go="ask">Change the login</button>',
        };
      },
      unread: function (body) { return setup.unread(body, start); },
    },
  });
})();
