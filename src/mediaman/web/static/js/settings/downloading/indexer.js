/**
 * settings/downloading/indexer.js — the view of one indexer and the one that adds one, and, as
 * D.sub, what the views below Downloading's first are made of. The first takes from it only the
 * answer to a refused add of categories.
 *
 * Such a view draws a [data-own] box, filled by S.paint(v) with what v.answer() gives: null, or
 * {key, tone, title, text, form, acts, side} (v.lead names the problem it shows). S.wire(v) sends
 * the presses of its buttons; one S does not know goes to v.press(verb, arg, button). A view that
 * sets v.changed is told of every edit, and S.wire also keeps its secret fields, and fills a
 * pasted API address into them.
 *
 * Load after core.js, words.js, fix.js and connect.js; nzbget.js and library.js after it.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  var C = MM.settings.downloadingConnect;
  var BASE = 'settings/downloading';
  var API = '/api/engine/downloading';
  var INDEXERS = '/api/engine/indexers';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var WHY = 'Your password makes sure nobody else can change where your downloads go.';
  var DOTS = { ok: 'ok', care: 'warn', bad: 'err', off: 'off' };
  var SLIDE_MS = 270; // a view's slide has ended

  var esc = D.esc;

  var S = D.sub = {};

  function problems() { return (D.data && D.data.problems) || []; }
  function keyOf(p) { return p.code + '|' + p.about + '|' + p.id; }
  function stands(key) { return problems().some(function (p) { return keyOf(p) === key; }); }

  /* ── Fields ── */

  S.card = function (title, sub, body, pad) {
    return '<div class="setg-card">' + (title ? '<div class="setg-card-hd"><div class="head-info"><h3>' + title + '</h3>' +
      (sub ? '<div class="sub">' + sub + '</div>' : '') + '</div></div>' : '') +
      '<div class="setg-card-bd' + (pad ? ' setg-card-bd--pad' : '') + '">' + body + '</div></div>';
  };

  /* A row with a place under it for why its field was refused. */
  S.row = function (label, sub, control, cls) {
    return '<div class="setg-row' + (cls ? ' ' + cls : '') + '"><div><div class="setg-row-lbl">' + label + '</div>' +
      (sub ? '<div class="setg-row-sub">' + sub + '</div>' : '') + '</div><div>' + control + '</div>' +
      '<p class="fld-sub setg-refused" data-why hidden></p></div>';
  };

  S.field = function (id, label, control, sub, optional) {
    return '<div class="fld"><label class="fld-lbl" for="' + id + '">' + label +
      (optional ? ' <span class="opt">optional</span>' : '') + '</label>' + control +
      '<p class="fld-sub" id="' + id + '-sub" data-why' + (sub ? '' : ' hidden') + '>' + (sub || '') + '</p></div>';
  };

  S.input = function (id, f, value, more) {
    return '<input class="inp" id="' + id + '" data-f="' + f + '" type="text" value="' + esc(value) +
      '" autocomplete="off" autocapitalize="off" spellcheck="false" aria-describedby="' + id + '-sub"' + (more || '') + '>';
  };

  /* A secret. A saved one is never sent to the page: it stands as Saved, and Replace empties it. */
  S.secret = function (id, label, noun, saved) {
    return '<div class="inp-wrap inp-secret' + (saved ? ' is-saved' : '') + '"><input class="inp" id="' + id +
      '" data-f="key" type="password" autocomplete="new-password" autocapitalize="off" spellcheck="false" aria-describedby="' + id + '-sub"' +
      (saved ? ' placeholder="New ' + noun + '"' : '') + '><span class="inp-secret-acts">' +
      '<button type="button" class="inp-reveal" aria-label="Show ' + label + '">Show</button>' +
      '<button type="button" class="inp-cancel" aria-label="Keep the saved ' + noun + '">Cancel</button></span>' +
      '<div class="inp-saved"><span class="inp-saved-st">' + D.ico('i-lock', 'inp-saved-ico') + 'Saved</span><span class="inp-secret-acts">' +
      '<button type="button" class="inp-replace" aria-label="Replace the saved ' + noun + '">Replace</button></span></div></div>';
  };

  function whyOf(input) {
    var box = input.closest('.fld') || input.closest('.setg-row');
    return box && box.querySelector('[data-why]');
  }

  S.refuse = function (input, why) {
    var line = whyOf(input);
    var fold = input.closest('details');
    if (fold) fold.open = true;
    input.setAttribute('aria-invalid', 'true');
    if (!line.hasAttribute('data-was')) line.setAttribute('data-was', line.textContent);
    line.textContent = why;
    line.hidden = false;
    line.classList.add('is-err');
    line.setAttribute('role', 'alert');
    input.focus();
    // Below the field, so focusing alone can leave it under the save bar.
    if (line.scrollIntoView) line.scrollIntoView({ block: 'nearest' });
  };

  function unrefuse(input) {
    if (!input.hasAttribute('aria-invalid')) return;
    var line = whyOf(input);
    if (!line) return;
    input.removeAttribute('aria-invalid');
    line.textContent = line.getAttribute('data-was');
    line.hidden = !line.textContent;
    line.removeAttribute('data-was');
    line.removeAttribute('role');
    line.classList.remove('is-err');
  }

  /* A line under a field that says what happened to it, not that it is wrong. */
  function note(input, text) {
    var line = whyOf(input);
    unrefuse(input);
    line.textContent = text;
    line.hidden = false;
  }

  /* A whole API address put into the address falls into its parts. */
  function paste(root, address) {
    var key = root.querySelector('[data-f="key"]');
    var got = C.split(address.value.trim());
    if (!got || !got.api_key || !key) return;
    address.value = got.base_url;
    var path = root.querySelector('[data-f="path"]');
    if (got.api_path && path) path.value = got.api_path;
    key.value = got.api_key;
    var wrap = key.closest('.inp-secret');
    wrap.classList.add('is-typed');
    if (wrap.classList.contains('is-saved')) wrap.classList.add('is-replacing');
    note(key, 'Taken from the address you pasted.');
  }

  function conceal(wrap) {
    var input = wrap.querySelector('.inp');
    var reveal = wrap.querySelector('.inp-reveal');
    input.type = 'password';
    reveal.textContent = 'Show';
    reveal.setAttribute('aria-label', reveal.getAttribute('aria-label').replace(/^\w+/, 'Show'));
  }

  function secretPress(wrap, target) {
    var input = wrap.querySelector('.inp');
    if (target.closest('.inp-replace')) {
      wrap.classList.add('is-replacing');
      wrap.classList.add('is-swapped');
      input.focus();
      return false;
    }
    if (target.closest('.inp-cancel')) {
      wrap.classList.remove('is-replacing');
      wrap.classList.remove('is-typed');
      input.value = '';
      conceal(wrap);
      unrefuse(input);
      wrap.querySelector('.inp-replace').focus();
      return true;
    }
    var reveal = target.closest('.inp-reveal');
    if (reveal) {
      if (input.type !== 'password') conceal(wrap);
      else {
        input.type = 'text';
        reveal.textContent = 'Hide';
        reveal.setAttribute('aria-label', reveal.getAttribute('aria-label').replace(/^\w+/, 'Hide'));
      }
    }
    return false;
  }

  S.wire = function (v) {
    function edited() { if (v.changed) v.changed(); }
    v.body.addEventListener('click', function (e) {
      // The fix in the answer has its own field, which fix.js sees to.
      var wrap = !e.target.closest('.dlg-fix') && e.target.closest('.inp-secret');
      if (wrap && secretPress(wrap, e.target)) edited();
      var button = e.target.closest('[data-act]');
      if (button && button.getAttribute('aria-disabled') !== 'true') S.press(v, button);
    });
    v.body.addEventListener('input', function (e) {
      var input = e.target;
      if (input.closest('.dlg-fix')) return;
      unrefuse(input);
      var wrap = input.closest('.inp-secret');
      if (wrap) {
        wrap.classList.toggle('is-typed', !!input.value);
        // Autofill may write a saved secret's hidden input: what a save would send is shown.
        if (input.value && wrap.classList.contains('is-saved')) wrap.classList.add('is-replacing');
      }
      if (input.getAttribute('data-f') === 'url') paste(v.body, input);
      edited();
    });
    v.body.addEventListener('change', function (e) {
      var input = e.target;
      if (input.getAttribute('data-f') === 'url' && !input.closest('.dlg-fix')) {
        var value = input.value.trim();
        if (value && !/^[a-z]+:\/\//i.test(value)) input.value = v.scheme + '://' + value;
        paste(v.body, input);
      }
      edited();
    });
  };

  /* ── The view's own answer ── */

  /* Draws what came of a check or a save, which also has Overview read again. */
  S.show = function (data) { return D.act(function () { return Promise.resolve(data); }); };

  S.failed = function (err) {
    if (err && err.error === 'reauth_cancelled') return;
    window.UIFeedback.error(MM.api.messageOf(err, NO_ANSWER));
  };

  function say(v) {
    var status = v.body.querySelector('[data-say]');
    var title = v.body.querySelector('[data-own] .dlg-now__t');
    if (status && title) status.textContent = title.textContent;
  }

  /* Writes *html* where it differs, keeping the focus on the same button. */
  function put(el, html) {
    if (el.dlgHtml === html) return;
    var had = el.contains(document.activeElement) ? document.activeElement : null;
    var name = had && ['data-act', 'data-you-go'].filter(function (a) { return had.hasAttribute(a); })[0];
    el.dlgHtml = html;
    el.innerHTML = html;
    if (!name) return;
    var again = el.querySelector('[' + name + '="' + had.getAttribute(name) + '"]');
    if (again) again.focus({ preventScroll: true });
  }

  function actHtml(v, act) {
    var cls = 'btn btn--' + act[2];
    var verb = act[0].split(':')[0];
    if (verb === 'go') {
      return '<button type="button" class="' + cls + '" data-you-go="' + esc(act[0].slice(3)) + '">' + esc(act[1]) + '</button>';
    }
    if (verb === 'visit') {
      var url = D.data.nzbget && D.data.nzbget.url;
      return /^https?:\/\//i.test(url || '') ? '<a class="' + cls + '" href="' + esc(url) +
        '" target="_blank" rel="noopener noreferrer">' + esc(act[1]) + '</a>' : '';
    }
    var mine = v.busy && v.busy.act === act[0];
    return '<button type="button" class="' + cls + '" data-act="' + esc(act[0]) + '"' + (v.busy ? ' aria-disabled="true"' : '') + '>' +
      (mine ? '<span class="btn-spinner" aria-hidden="true"></span>' + v.busy.label : esc(act[1])) + '</button>';
  }

  S.paint = function (v) {
    var box = v.body.querySelector('[data-own]');
    if (!box) return;
    var a = v.checking ? { key: 'checking', title: 'Checking…', busy: true } : v.answer();
    var had = box.contains(document.activeElement);
    box.hidden = !a;
    if (!a) {
      box.removeAttribute('data-key');
      box.innerHTML = '';
      return;
    }
    if (box.getAttribute('data-key') !== a.key) {
      var fade = box.hasAttribute('data-key') ? ' fade-in' : '';
      box.setAttribute('data-key', a.key);
      box.innerHTML = '<div class="dlg-now__in' + fade + '"><div class="dlgf-line' + (a.side || a.busy ? '' : ' is-top') + '">' +
        (a.busy ? '<span class="btn-spinner" aria-hidden="true"></span>' : '<span class="conn-dot" aria-hidden="true"></span>') +
        '<div class="dlgf-line__t"><h3 class="dlg-now__t" tabindex="-1"></h3><div data-text></div><div data-fix></div><div data-acts></div></div>' +
        '<div data-side></div></div></div>';
      if (a.form) box.querySelector('[data-fix]').appendChild(D.fix(a.form));
    }
    var dot = box.querySelector('.conn-dot');
    if (dot) dot.className = 'conn-dot ' + DOTS[a.tone];
    var title = box.querySelector('.dlg-now__t');
    title.textContent = a.title;
    var why = v.said && v.said.key === v.lead ? v.said.text : '';
    var text = (a.text || []).concat(v.busy && v.busy.note).filter(Boolean);
    put(box.querySelector('[data-text]'), text.map(function (line) { return '<p>' + esc(line) + '</p>'; }).join('') +
      (why ? '<p class="fld-sub is-err" role="alert">' + esc(why) + '</p>' : ''));
    put(box.querySelector('[data-acts]'), a.acts && a.acts.length
      ? '<div class="dlg-acts">' + a.acts.map(function (act) { return actHtml(v, act); }).join('') + '</div>' : '');
    put(box.querySelector('[data-side]'), a.side
      ? '<button type="button" class="btn-test" data-act="' + esc(a.side[0]) + '">' + esc(a.side[1]) + '</button>' : '');
    if (had && !box.contains(document.activeElement)) title.focus({ preventScroll: true });
  };

  /* The answer for a problem: its words, its field and its buttons. */
  S.fromProblem = function (v, p) {
    var key = keyOf(p);
    var words = W.problem(p, D.data, { again: v.tried[key] });
    var todo = words.todo;
    var acts = words.acts;
    var form = words.form;
    // NZBGet took the Resume and is paused all the same.
    if (p.code === 'nzbget_paused' && v.tried[key]) {
      todo = 'NZBGet is still paused. Resume it there; its settings may hold an error.';
      acts = [['visit', 'Open NZBGet', 'primary'], ['check:nzbget', 'Check again', 'ghost']];
    }
    v.lead = key;
    return {
      key: form ? [p.about, p.id, form.field, form.label].join('|') : key,
      tone: W.tone(p),
      title: words.title,
      text: [words.text, todo],
      form: form && {
        id: 'dlgf-fix-' + v.name + '-' + v.arg, field: form.field, label: form.label, value: form.value,
        help: form.help, submit: form.submit,
        scheme: form.save === 'nzbget_url' ? 'http' : form.save === 'indexer_url' ? 'https' : null,
        send: function (value) { return send(v, p, form, value); }
      },
      acts: acts.slice()
    };
  };

  /* The answer's field: resolves with why the value was not taken, or with nothing. */
  function send(v, p, form, value) {
    var sent;
    var skipped = false; // saved, with the check not run or not got to it
    if (form.save === 'mapping') {
      sent = D.act(function () {
        return MM.api.post('/api/engine/path-mappings', { client_id: D.data.nzbget.id, remote_prefix: p.path, local_prefix: value })
          .then(function (got) {
            // Saved, whatever becomes of the check: the frame then reads the page again.
            return MM.api.post(API + '/check', { what: 'nzbget' }).catch(function () { return got; });
          });
      }, form.confirm).then(function () {
        var why = C.missed(D.data, { what: 'nzbget' });
        if (why) window.UIFeedback.error('Saved, but not checked. ' + why);
        skipped = !!why;
        return '';
      }, function (err) {
        if (err && err.error === 'not_a_folder') return 'mediaman can’t find that folder. Check the path, and that mediaman can open it.';
        throw err;
      });
    } else {
      var typed;
      if (form.save === 'indexer_url') {
        // A site that has nothing at its path is told the whole address, path and all.
        var whole = p.what === 'path' && C.split(value, true);
        typed = whole ? { id: p.id, address: whole.base_url, key: whole.api_key, path: whole.api_path || '/api' }
          : { id: p.id, address: value };
      } else if (form.save === 'indexer_key') {
        typed = { id: p.id, key: value };
      }
      var request = typed ? C.indexer(typed, D.data)
        : C.nzbget(form.save === 'nzbget_url' ? { url: value } : { password: value }, D.data);
      sent = request.then(function (result) {
        // Nothing was saved: the server or the field's own check refused it.
        if (result.id === null) return result.text;
        if (!result.checked) window.UIFeedback.error(result.text);
        skipped = !result.checked;
        return S.show(result.data).then(function () { return ''; });
      });
    }
    v.said = null;
    return sent.then(function (refused) {
      if (refused) return refused;
      v.fresh = !skipped;
      var still = problems().filter(function (q) {
        if (q.about !== p.about || q.id !== p.id || !D.asksFor(q, p.path)) return false;
        var now = W.problem(q, D.data).form;
        return !!now && now.field === form.field;
      })[0];
      S.paint(v);
      if (!still) { say(v); return ''; }
      return skipped ? '' : W.problem(still, D.data).form.again;
    }, function (err) {
      if (err && err.status === 404) { D.removed(); return ''; }
      throw err;
    });
  }

  /* Asks NZBGet, or an indexer, and draws what it said. */
  S.check = function (v, what) {
    if (v.busy || v.checking) return;
    var lead = v.lead;
    v.checking = true;
    v.said = null;
    S.paint(v);
    D.act(function () {
      return MM.api.post(API + '/check', what).catch(function (err) {
        // Removed meanwhile: the frame reads the page again, without it.
        if (err && err.status === 404) return null;
        throw err;
      });
    }, { title: 'Check now?', descText: WHY }).then(function () {
      var why = C.missed(D.data, what);
      if (why) window.UIFeedback.error('Not checked. ' + why);
      v.checking = false;
      v.fresh = !why;
      // Not asked, so it has not failed to answer again.
      if (!why && lead && stands(lead)) v.tried[lead] = true;
      S.paint(v);
      say(v);
    }, function (err) {
      v.checking = false;
      S.failed(err);
      S.paint(v);
    });
  };

  /* A change of NZBGet's settings: the categories of *kinds* added or, with none named, its
     renaming switched off. */
  S.change = function (kinds) {
    var change = kinds ? { label: 'Adding…', title: 'Add the categories?', send: function () { return MM.api.post(API + '/categories', { kinds: kinds }); } }
      : { label: 'Switching off…', title: 'Switch it off?', send: function () { return MM.api.post(API + '/stop-renaming', {}); } };
    // NZBGet is restarted and then watched, so the answer is slow to come.
    change.note = 'This can take a minute while NZBGet restarts.';
    return change;
  };

  /* Makes it. A refusal stays as the view's answer until something else is pressed. */
  function make(v, act, kinds) {
    var change = S.change(kinds);
    v.busy = { act: act, label: change.label, note: change.note };
    v.said = null;
    v.refused = null;
    S.paint(v);
    D.act(change.send, { title: change.title, descText: WHY })
      .then(function () {
        v.busy = null;
        v.fresh = true;
        S.paint(v);
        say(v);
      }, function (err) {
        v.busy = null;
        if (err && String(err.error).indexOf('nzbget_') === 0) {
          v.refused = { code: err.error, message: err.data.message, kinds: kinds };
          S.paint(v);
          say(v);
          // Some are refused with the change saved: the page is read again.
          D.reload();
          return;
        }
        S.failed(err);
        S.paint(v);
      });
  }

  /* The refusal still to be shown, if any. */
  S.refused = function (v) {
    // Another press is changing them: its result takes this one's place.
    if (v.refused && v.refused.code === 'nzbget_adding' && !problems().some(function (p) { return p.code === S.about(v.refused); })) {
      v.refused = null;
    }
    return v.refused;
  };

  /* The code of the problem that the refused change was to end. */
  S.about = function (refused) { return refused.kinds ? 'category_missing' : 'nzbget_renames'; };

  /* The answer for such a refusal. *byHand* says where the names and folders to copy are. */
  S.refusedAnswer = function (v, byHand) {
    var words = W.refusal(v.refused.code, v.refused.message);
    var kinds = v.refused.kinds;
    var buttons = {
      again: [kinds ? 'cats:' + kinds.join(',') : 'stop-renaming', 'Try again'], resume: ['resume', 'Resume'],
      check: ['check:nzbget', 'Check again'], visit: ['visit', 'Open NZBGet']
    };
    v.lead = null;
    return {
      key: 'refused ' + v.refused.code, tone: words.tone, title: words.title,
      text: [words.text, !words.byHand ? '' : kinds ? 'Add ' + (kinds.length > 1 ? 'them' : 'it') + ' in NZBGet by hand' + byHand
        : W.STOP_RENAMING],
      acts: words.next.map(function (next, i) { return buttons[next].concat(i ? 'ghost' : 'primary'); })
    };
  };

  /* The same away from a library's page: what must be done by hand leads to each one's. */
  S.refusedAway = function (v) {
    var a = S.refusedAnswer(v, ': each library’s page has the name and folder to copy.');
    if (v.refused.kinds && W.refusal(v.refused.code).byHand) {
      a.acts = a.acts.concat(v.refused.kinds.map(function (kind) {
        return ['go:' + BASE + '/library-' + kind, 'Show ' + W.KINDS[kind], 'ghost'];
      }));
    }
    return a;
  };

  /* A press that changes something, with its button spinning. Resolves true once done. */
  S.work = function (v, act, label, request, title) {
    var lead = v.lead;
    v.busy = { act: act, label: label };
    v.said = null;
    S.paint(v);
    return D.act(request, { title: title, descText: WHY }).then(function () {
      v.busy = null;
      if (lead && stands(lead)) v.tried[lead] = true;
      S.paint(v);
      say(v);
      return true;
    }, function (err) {
      v.busy = null;
      if (lead && err && err.status >= 400 && err.data && err.data.message) v.said = { key: lead, text: err.data.message };
      else S.failed(err);
      S.paint(v);
      return false;
    });
  };

  S.press = function (v, button) {
    var act = button.getAttribute('data-act');
    var colon = act.indexOf(':');
    var verb = colon < 0 ? act : act.slice(0, colon);
    var arg = colon < 0 ? '' : act.slice(colon + 1);
    if (v.busy || v.checking) return;
    // The next step taken, the refusal has been read.
    if (verb === 'check' || verb === 'resume') v.refused = null;
    if (verb === 'check') {
      var at = arg.split(':');
      S.check(v, at[1] ? { what: at[0], id: Number(at[1]) } : { what: at[0] });
    } else if (verb === 'resume') {
      S.work(v, act, 'Resuming…', function () { return MM.api.post(API + '/resume', {}); }, 'Resume NZBGet?');
    } else if (verb === 'cats') {
      make(v, act, arg.split(','));
    } else if (verb === 'stop-renaming') {
      make(v, act, null);
    } else if (verb === 'switch-nzb') {
      S.work(v, act, 'Switching on…', function () { return MM.api.put('/api/engine/clients/' + D.data.nzbget.id, { enabled: true }); }, 'Switch NZBGet on?');
    } else {
      v.press(verb, arg, button);
    }
  };

  /* Back to Downloading, the focus then on what *sel* names, marked as new where *mark*. */
  S.arrive = function (view, sel, mark) {
    function shown(e) {
      var d = e.detail || {};
      if (d.group !== 'settings' || d.view !== view) return;
      document.removeEventListener('mm:you-shown', shown);
      // After the pane has put the focus back where the step came from.
      setTimeout(function () {
        var el = document.querySelector(sel);
        if (!el) return;
        el.focus({ preventScroll: true });
        if (mark) el.classList.add('is-new');
      }, 0);
    }
    document.addEventListener('mm:you-shown', shown);
  };

  S.home = function (sel, mark) {
    S.arrive(BASE, sel, mark);
    D.up();
  };

  S.top = function (v) {
    if (v.el && v.el.scrollTo) v.el.scrollTo({ top: 0, behavior: 'smooth' });
  };

  /* ── One indexer ── */

  function rowOf(id) {
    return ((D.data && D.data.indexers) || []).filter(function (i) { return i.id === id; })[0] || null;
  }

  function number(n) { return Number(n).toLocaleString('en-GB'); }

  function short(name) { return name.length > 40 ? name.slice(0, 38) + '…' : name; }

  /* On its own page a problem need not name the indexer, unless what is left is no sentence:
     "Is used up for today". */
  function unnamed(title, name) {
    var cut = title.indexOf('… ');
    var from = title.indexOf(name + ' ') === 0 ? name.length + 1
      : cut > 0 && name.indexOf(title.slice(0, cut)) === 0 ? cut + 2 : 0;
    var rest = title.slice(from);
    return from && !/^(is|isn’t|has) /i.test(rest) ? rest.charAt(0).toUpperCase() + rest.slice(1) : title;
  }

  function answer(v) {
    var row = rowOf(Number(v.arg));
    v.lead = null;
    if (!row) return null;
    var expiry = function (p) { return p.code === 'indexer_expiring' || p.code === 'indexer_expired' ? 1 : 0; };
    var mine = problems().filter(function (p) {
      // With none switched on, the first one is where to switch one on.
      return p.about === 'indexer' && (p.id === row.id || p.code === 'indexers_off' && D.data.indexers[0].id === row.id);
    }).sort(function (a, b) { return expiry(a) - expiry(b); });
    if (mine.length) {
      var a = S.fromProblem(v, mine[0]);
      // Its dot says what its row in the list says.
      a.tone = W.indexerLine(row, D.data)[0];
      a.title = unnamed(a.title, row.name);
      a.acts = a.acts.filter(function (act) { return act[0] !== 'go:' + BASE + '/indexer-new'; });
      return a;
    }
    var said = W.indexerLine(row, D.data)[0];
    if (!row.enabled) return { key: 'off', tone: said, title: 'Switched off', text: ['mediaman leaves it alone.'] };
    if (!row.search_enabled && !row.rss_enabled) {
      return { key: 'unused', tone: said, title: 'Never used', text: ['Searching and new releases are both off.'] };
    }
    var check = ['check:indexer:' + row.id, 'Check now'];
    if (row.state === 'new') {
      return { key: 'new', tone: 'off', title: 'Not checked yet', text: ['mediaman has not asked it for anything.'], side: check };
    }
    var searched = row.searched_at ? 'Searched ' + W.ago(row.searched_at, D.data.now) +
      (row.rss_enabled && row.read_at ? ', new releases read ' + W.ago(row.read_at, D.data.now) : '') + '.' : 'Not searched yet.';
    return {
      key: v.fresh ? 'fresh' : 'ok', tone: 'ok', title: 'Working',
      text: [v.fresh ? 'Checked just now. The key is good.' : searched], side: check
    };
  }

  function reminder(row) {
    if (!D.data.email) {
      return 'Reminders need email. <button type="button" class="dlgf-lk" data-you-go="settings/integrations">Set it up</button>';
    }
    if (!row.enabled) return 'No reminder comes while it is switched off.';
    if (row.expires_in !== null && row.expires_in < 0) return 'No more mail comes after the date.';
    return row.expires_on ? 'You get a mail 30, 14 and 7 days before.' : 'Add the date and you get a mail before it runs out.';
  }

  function dateInput(id, value) {
    return '<input class="inp dlgf-date__in" id="' + id + '" data-f="exp" type="date" value="' + esc(value || '') +
      '" min="2000-01-01" max="9999-12-31" aria-label="Paid until">';
  }

  function useRow(f, label, used, limit) {
    var full = limit && used >= limit;
    // Past a limit that was lowered today, "23 of 1" would read as nonsense.
    var said = !full ? number(used) + (limit ? ' of ' + number(limit) : '') + ' today'
      : 'Today’s ' + (limit === 1 ? '1 ' + (f === 'lq' ? 'search' : 'download') + ' is'
        : number(limit) + ' ' + label.toLowerCase() + ' are') + ' used up';
    return S.row(label, '<span>' + said + '</span>' +
      (limit ? '<progress class="watch-bar dlgf-meter' + (full ? ' is-full' : '') + '" max="100" value="' +
        Math.min(100, used / limit * 100) + '" aria-hidden="true"></progress>' : ''),
    '<div class="thresh-field"><input class="inp inp--num dlgf-limit" data-f="' + f + '" inputmode="numeric" value="' +
      (limit ? number(limit) : '') + '" placeholder="No limit" autocomplete="off" aria-label="' + label +
      ' a day, at most"><span class="unit">a day</span></div>', 'dlgf-use');
  }

  function flds(lead, inner) { return '<div class="dlgf-flds' + (lead ? ' dlgf-flds--lead' : '') + '">' + inner + '</div>'; }

  function rarely(inner) {
    return '<details class="fold-more dlgf-fold"><summary>' + D.ico('i-chevron-down') + 'Rarely needed</summary>' + flds(false, inner) + '</details>';
  }

  function categoriesField(id, value) {
    return S.field(id + '-cats', 'Categories', S.input(id + '-cats', 'cats', value, ' placeholder="The usual ones"'),
      'Newznab numbers, with commas between. Empty means the usual film, TV and anime ones.');
  }

  /* What the limits leave mediaman to do: under four searches a day, next to nothing by itself. */
  function limitNote(row) {
    var searches = row.daily_query_limit;
    if (searches === 1) return ' With one search a day, mediaman searches here only when you ask.';
    if (searches && searches < 4) {
      return row.rss_enabled
        ? ' With so few searches, mediaman picks up new releases here once a day and searches only when you ask.'
        : ' With so few searches, mediaman searches here once a day by itself, and otherwise only when you ask.';
    }
    return searches || row.daily_grab_limit ? ' Half of each limit is kept for what people ask for.' : '';
  }

  function cardsHtml(row) {
    var id = 'dlgf-idx-' + row.id;
    var used = row.used || { searches: 0, downloads: 0 };
    return S.card('Membership', '', S.row('Paid until', reminder(row), '<div class="dlgf-date">' + dateInput(id + '-exp', row.expires_on) +
        '<button type="button" class="btn btn--ghost btn--sm" data-act="clear-date" aria-label="Clear paid until"' +
        (row.expires_on ? '' : ' hidden') + '>Clear</button></div>', 'dlgf-paid')) +
      S.card('What it allows', 'As their site puts it.' + limitNote(row),
        useRow('lq', 'Searches', used.searches, row.daily_query_limit) + useRow('lg', 'Downloads', used.downloads, row.daily_grab_limit)) +
      S.card('', '', S.row('Use this indexer', '', D.tog('enabled', row.enabled, 'Use this indexer')) +
        D.foldHtml(S.row('Search it for what people ask for', '', D.tog('search', row.search_enabled, 'Search it for what people ask for')) +
          S.row('Pick up its new releases', '', D.tog('rss', row.rss_enabled, 'Pick up its new releases')),
        row.enabled, 'data-use')) +
      S.card('Connection', '', flds(true,
        S.field(id + '-url', 'Address', S.input(id + '-url', 'url', row.base_url, ' inputmode="url"')) +
        S.field(id + '-key', 'API key', S.secret(id + '-key', 'API key', 'key', row.has_key))) +
        rarely(S.field(id + '-path', 'API path', S.input(id + '-path', 'path', row.api_path)) +
          categoriesField(id, (row.categories || []).join(', '))), true) +
      '<button type="button" class="btn yo-wide-btn dlgf-remove" data-act="remove">Remove this indexer</button>';
  }

  function nameField(id, value, more) {
    return S.field(id, 'Name', S.input(id, 'name', value, ' maxlength="100"' + (more || '')));
  }

  /* What mediaman calls the indexer at *url* unless told otherwise. */
  function givenName(url, id) {
    return C.nameOf(url, D.data.indexers.filter(function (i) { return i.id !== id; }).map(function (i) { return i.name; }));
  }

  /* What of the record the cards show: they are drawn again only when this changes. */
  function shownOf(row) {
    return JSON.stringify([row.name, row.base_url, row.api_path, row.categories, row.enabled, row.search_enabled,
      row.rss_enabled, row.has_key, row.expires_on, row.expires_in, row.daily_query_limit, row.daily_grab_limit, row.used, D.data.email]);
  }

  function field(v, f) { return v.body.querySelector('[data-f="' + f + '"]'); }

  function on(v, key) { return v.body.querySelector('[data-tog="' + key + '"]').classList.contains('on'); }

  function read(v) {
    var values = {};
    ['exp', 'lq', 'lg', 'url', 'key', 'name', 'path', 'cats'].forEach(function (f) { values[f] = field(v, f).value.trim(); });
    values.enabled = on(v, 'enabled');
    values.search = on(v, 'search');
    values.rss = on(v, 'rss');
    return values;
  }

  function plainLimit(text) { return text.replace(/[,\s]/g, ''); }

  function badLimit(text) {
    var n = plainLimit(text);
    return n && !(/^\d{1,7}$/.test(n) && n >= 1 && n <= 1000000) ? 'A whole number, up to 1,000,000. Empty means no limit.' : '';
  }

  /* A date half typed reads as empty, which would clear the saved one. */
  function badDate(input) {
    if (input.validity && input.validity.badInput) return 'That isn’t a whole date.';
    return input.value && input.value < '2000-01-01' ? 'Choose a date in this century.' : '';
  }

  function badCategories(text) {
    return text && !/^\d{1,5}(\s*,\s*\d{1,5})*$/.test(text) ? 'Numbers only, with commas between: 2000, 5000.' : '';
  }

  function categories(text) { return text ? text.split(',').map(Number) : []; }

  /* Refuses the first wrong field; false where there is none. */
  function wrong(v, checks) {
    for (var i = 0; i < checks.length; i++) {
      if (checks[i][1]) {
        S.refuse(field(v, checks[i][0]), checks[i][1]);
        return true;
      }
    }
    return false;
  }

  function refusal(message) { return new MM.api.APIError('invalid', message, 422, null, { message: message }); }

  // The input of this page that each name of connect.js's and the server's stands for.
  var INPUTS = { address: 'url', key: 'key', path: 'path', name: 'name', categories: 'cats', expires_on: 'exp', daily_query_limit: 'lq', daily_grab_limit: 'lg' };

  function save(v, values) {
    var id = Number(v.arg);
    var base = v.base;
    var changed = function (f) { return values[f] !== base[f]; };
    var no = wrong(v, [
      ['exp', badDate(field(v, 'exp'))],
      ['lq', badLimit(values.lq)],
      ['lg', badLimit(values.lg)],
      ['url', changed('url') ? C.badUrl(values.url) : ''],
      ['path', changed('path') && !/^\/[^\s?#]*$/.test(values.path) ? 'It starts with a slash, such as /api.' : ''],
      ['cats', changed('cats') ? badCategories(values.cats) : '']
    ]);
    if (no) return false;

    var row = rowOf(id);
    // Emptied, it goes back to the name taken from the address.
    if (!values.name && row) values.name = field(v, 'name').value = givenName(values.url || row.base_url, id);

    var more = {};
    if (changed('name')) more.name = values.name;
    if (changed('cats')) more.categories = categories(values.cats);
    if (changed('exp')) more.expires_on = values.exp || null;
    if (plainLimit(values.lq) !== plainLimit(base.lq)) more.daily_query_limit = Number(plainLimit(values.lq)) || null;
    if (plainLimit(values.lg) !== plainLimit(base.lg)) more.daily_grab_limit = Number(plainLimit(values.lg)) || null;
    if (changed('enabled')) more.enabled = values.enabled;
    if (changed('search')) more.search_enabled = values.search;
    if (changed('rss')) more.rss_enabled = values.rss;

    var typed = { id: id, more: more };
    if (changed('url')) typed.address = values.url;
    if (values.key) typed.key = values.key;
    if (changed('path')) typed.path = values.path;

    if (!('address' in typed || 'key' in typed || 'path' in typed)) {
      if (!Object.keys(more).length) return Promise.resolve();
      return D.act(function () { return MM.api.put(INDEXERS + '/' + id, more); }, { title: 'Save these settings?', descText: WHY })
        .then(function () {}, function (err) {
          var no = C.refusal(err);
          if (!no) throw err;
          S.refuse(field(v, INPUTS[no.field] || 'name'), no.text);
          throw refusal(no.text);
        });
    }

    v.checking = true;
    S.paint(v);
    return C.indexer(typed, D.data).then(function (result) {
      v.checking = false;
      if (result.id === null) {
        var input = field(v, INPUTS[result.field] || 'url');
        S.paint(v);
        S.refuse(input, result.text);
        throw refusal(result.text);
      }
      v.fresh = result.checked;
      if (!result.checked) window.UIFeedback.error(result.text);
      return S.show(result.data).then(function () {
        return function () {
          S.paint(v);
          S.top(v);
          say(v);
        };
      });
    }, function (err) {
      v.checking = false;
      S.paint(v);
      throw err;
    });
  }

  function focusDate(v) {
    var input = field(v, 'exp');
    if (!input) return;
    if (input.scrollIntoView) input.scrollIntoView({ block: 'center' });
    input.focus({ preventScroll: true });
    // The calendar opens only on a press of its own.
    try { input.showPicker(); } catch (e) { /* the field has the focus */ }
  }

  function aYearOn(row, today) {
    var from = row.expires_in < 0 ? today : row.expires_on;
    var rest = from.slice(4);
    return (Number(from.slice(0, 4)) + 1) + (rest === '-02-29' ? '-02-28' : rest);
  }

  /* The date as it now is, in a field that unsaved edits kept from being drawn again. */
  function dated(v, day) {
    var input = field(v, 'exp');
    if (!input || !D.isDirty()) return;
    input.value = day || '';
    v.base.exp = day || '';
    v.changed();
  }

  function renew(v, act, id) {
    var row = rowOf(id);
    if (!row) return;
    var url = INDEXERS + '/' + id;
    var was = row.expires_on;
    var next = aYearOn(row, D.data.today);
    S.work(v, act, 'Saving…', function () { return MM.api.put(url, { expires_on: next }); }, 'Save the date?').then(function (done) {
      if (!done) return;
      dated(v, next);
      window.UIFeedback.toast('Paid until ' + W.date(next) + '.', {
        variant: 'success',
        action: {
          label: 'Undo',
          onClick: function () {
            D.act(function () { return MM.api.put(url, { expires_on: was }); }, { title: 'Save the date?', descText: WHY })
              .then(function () { dated(v, was); }, S.failed);
          }
        }
      });
    });
  }

  function remove(v, row) {
    window.UIFeedback.confirm({
      title: 'Remove ' + short(row.name) + '?',
      body: 'Its key, limits and end date go for good. What it found stays in your library.',
      confirmLabel: 'Remove',
      confirmVariant: 'danger'
    }).then(function (yes) {
      if (!yes) return;
      v.removing = true;
      D.act(function () {
        return MM.api.delete(INDEXERS + '/' + row.id).catch(function (err) {
          // Removed by someone else meanwhile: it is gone, as asked.
          if (err && err.status === 404) return null;
          throw err;
        });
      }, { title: 'Remove it?', descText: WHY }).then(function () {
        D.drop();
        S.home('[data-you-go="' + BASE + '/indexer-new"]');
      }, function (err) {
        v.removing = false;
        S.failed(err);
      });
    });
  }

  function cards(v) {
    var row = rowOf(Number(v.arg));
    var box = v.body.querySelector('[data-cards]');
    var open = box.querySelector('details');
    var title = v.body.querySelector('[data-name]');
    var had = (box.contains(document.activeElement) || title.contains(document.activeElement)) &&
      document.activeElement.getAttribute('data-f');
    var unfolded = open && open.open;
    title.innerHTML = nameField('dlgf-idx-' + row.id + '-name', row.name);
    box.innerHTML = cardsHtml(row);
    v.shownOf = shownOf(row);
    if (unfolded) box.querySelector('details').open = true;
    if (had) field(v, had).focus({ preventScroll: true });
    Array.prototype.forEach.call(box.querySelectorAll('[data-tog]'), function (tog) {
      D.wireTog(tog, function (isOn) {
        if (tog.getAttribute('data-tog') === 'enabled') D.fold(box.querySelector('[data-use]'), isOn);
        v.changed();
      });
    });
    var date = field(v, 'exp');
    var clear = box.querySelector('[data-act="clear-date"]');
    date.addEventListener('input', function () { clear.hidden = !date.value; });
    v.changed = D.edit(v, { read: function () { return read(v); }, save: function (values) { return save(v, values); } });
    v.base = read(v);
  }

  /* ── Adding one ── */

  function addHtml() {
    var id = 'dlgf-idx-new';
    return '<form data-add novalidate>' + S.card('', '', flds(true,
      S.field(id + '-url', 'Address', S.input(id + '-url', 'url', '', ' inputmode="url" placeholder="https://indexer.example"')) +
      S.field(id + '-key', 'API key', S.secret(id + '-key', 'API key', 'key', false)) +
      nameField(id + '-name', '', ' placeholder="Taken from the address"') +
      S.field(id + '-exp', 'Paid until', dateInput(id + '-exp', ''), D.data.email ? 'You get a mail before it runs out.' : '', true)) +
      rarely(S.field(id + '-path', 'API path', S.input(id + '-path', 'path', '/api')) + categoriesField(id, '')), true) +
      '<p class="fld-sub is-err dlgf-why" role="alert" data-form-why hidden></p>' +
      '<div class="dlg-acts dlgf-end"><button type="submit" class="btn btn--primary">Add and check</button></div></form>';
  }

  /* While it is sent, the form's button spins and its fields stay as they are. */
  S.sending = function (form, on, label) {
    form.dlgSending = on;
    var button = form.querySelector('[type="submit"]');
    button.setAttribute('aria-disabled', String(on));
    button.innerHTML = on ? '<span class="btn-spinner" aria-hidden="true"></span>Checking…' : label;
    Array.prototype.forEach.call(form.querySelectorAll('input'), function (input) { input.readOnly = on; });
  };

  /* A form's failure that no field is at fault for, said above its button. */
  S.formWhy = function (form, text) {
    var line = form.querySelector('[data-form-why]');
    line.textContent = text;
    line.hidden = !text;
  };

  function add(v, form) {
    if (form.dlgSending) return;
    var typed = {};
    ['url', 'key', 'exp', 'name', 'path', 'cats'].forEach(function (f) { typed[f] = field(v, f).value.trim(); });
    S.formWhy(form, '');
    if (wrong(v, [
      ['url', C.badUrl(typed.url)],
      ['key', typed.key ? '' : 'Paste the key.'],
      ['exp', badDate(field(v, 'exp'))],
      ['path', typed.path && !/^\/[^\s?#]*$/.test(typed.path) ? 'It starts with a slash, such as /api.' : ''],
      ['cats', badCategories(typed.cats)]
    ])) return;
    var more = {};
    if (form.dlgNamed) more.name = typed.name;
    if (typed.exp) more.expires_on = typed.exp;
    if (typed.cats) more.categories = categories(typed.cats);
    S.sending(form, true);
    C.indexer({ address: typed.url, key: typed.key, path: typed.path, more: more }, D.data).then(function (result) {
      if (result.id === null) {
        S.sending(form, false, 'Add and check');
        S.refuse(field(v, INPUTS[result.field] || 'url'), result.text);
        return null;
      }
      if (!result.checked) window.UIFeedback.error(result.text);
      return S.show(result.data).then(function () { added(v, result); });
    }, function (err) {
      S.sending(form, false, 'Add and check');
      if (err && err.error === 'reauth_cancelled') return;
      S.formWhy(form, MM.api.messageOf(err, NO_ANSWER));
    });
  }

  /* The name offered follows the address until one is typed over it. */
  function offerName(v, form) {
    function offer() {
      var url = field(v, 'url').value.trim();
      if (!form.dlgNamed) field(v, 'name').value = url ? givenName(url) : '';
    }
    form.addEventListener('input', function (e) {
      var f = e.target.getAttribute('data-f');
      if (f === 'name') form.dlgNamed = !!e.target.value.trim();
      else if (f === 'url') offer();
    });
    // Left empty, it is filled again.
    form.addEventListener('change', offer);
  }

  /* One that works goes to its row in the list; one that does not, to its own page. */
  function added(v, result) {
    // Stepped away, or the pane shut, while it was checked: nothing is moved under them.
    if (v.left || MM.you.shown && !MM.you.shown('settings')) return;
    var path = BASE + '/indexer-' + result.id;
    if (!result.field) {
      S.home('[data-you-go="' + path + '"]', true);
      return;
    }
    S.arrive(path, '[data-downloading] [data-own] .dlg-now__t');
    MM.you.go(path, { replace: true });
  }

  D.register('indexer', {
    title: function (v) {
      var row = rowOf(Number(v.arg));
      if (v.arg === 'new') return 'Add an indexer';
      if (row) v.shownName = row.name;
      return v.shownName || 'Indexer';
    },
    exists: function (v) { return v.arg === 'new' || v.removing || !!rowOf(Number(v.arg)); },
    draw: function (v) {
      var adding = v.arg === 'new';
      v.tried = {};
      v.scheme = 'https';
      v.body.innerHTML = '<div class="setg-block dlg dlgf' + (adding ? '' : ' dlgf-named') + '">' +
        D.head(v, adding ? 'The address and key are on your account page at the indexer.' : '') +
        (adding ? '' : '<div class="dlgf-title" data-name></div><div class="dlg-now dlgf-own" data-own hidden></div>') +
        '<div data-cards></div><p class="sr-only" role="status" data-say></p></div>';
      v.answer = function () { return answer(v); };
      v.press = function (verb, arg) {
        if (verb === 'renew') renew(v, 'renew:' + arg, Number(arg));
        else if (verb === 'date') focusDate(v);
        else if (verb === 'switch-idx') {
          var one = rowOf(Number(arg));
          var body = { enabled: true };
          if (!one.search_enabled && !one.rss_enabled) body.search_enabled = body.rss_enabled = true;
          S.work(v, 'switch-idx:' + arg, 'Switching on…', function () { return MM.api.put(INDEXERS + '/' + one.id, body); }, 'Switch it on?');
        } else if (verb === 'clear-date') {
          var date = field(v, 'exp');
          date.value = '';
          v.body.querySelector('[data-act="clear-date"]').hidden = true;
          // Not the field: on a phone that opens the date picker, which fills in today.
          var row = date.closest('.dlgf-date');
          row.setAttribute('tabindex', '-1');
          row.focus({ preventScroll: true });
          v.changed();
        } else if (verb === 'remove') {
          remove(v, rowOf(Number(v.arg)));
        }
      };
      S.wire(v);
      if (adding) {
        var box = v.body.querySelector('[data-cards]');
        box.innerHTML = addHtml();
        var form = box.querySelector('[data-add]');
        offerName(v, form);
        form.addEventListener('submit', function (e) {
          e.preventDefault();
          add(v, form);
        });
        return;
      }
      cards(v);
      S.paint(v);
    },
    redraw: function (v, why) {
      if (v.arg === 'new' || v.removing) return;
      var row = rowOf(Number(v.arg));
      var title = v.body.querySelector('h2');
      if (title.textContent !== row.name) title.textContent = row.name;
      if (why === 'saved' || why === 'discard' || !D.isDirty() && v.shownOf !== shownOf(row)) cards(v);
      S.paint(v);
    },
    shown: function (v) {
      // Once the view has slid in, or the calendar opens beside where it was.
      if (v.state.focus === 'expires_on') setTimeout(function () { focusDate(v); }, SLIDE_MS);
    },
    gone: function (v) { v.left = true; }
  });
})();
