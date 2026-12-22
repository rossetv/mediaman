/**
 * settings/engine_indexers.js — the Indexers section, and the list of saved records it shares
 * with the Download clients section (settings/engine_clients.js).
 *
 * A list of records is drawn from its JSON routes: each row says how the record is doing and
 * has Test, Edit and Remove; Edit and Add open a form in place, Remove asks in place. The
 * forms are `.inline-form`, so the save bar never counts them: each saves on its own.
 * A create, a new key or password, or a changed address needs the password again
 * (MM.reauth.run). What a record holds is untrusted: it is only ever set as text.
 *
 * settings.js starts the older modules by name; these start themselves when their script
 * loads, and read their list each time their section is shown.
 *
 * Cross-module dependencies:
 *   MM.api, MM.reauth, MM.dom, MM.settings.rows, window.UIFeedback
 *
 * Exposes:
 *   MM.settings.engineRecords.start(config)
 *   MM.settings.engineRecords.state(tone, text, why)
 *   MM.settings.engineRecords.host(url)
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var el = window.MM.dom.el;

  var seq = 0;
  function uid(name) { return 'eng-' + name + '-' + (++seq); }

  function button(text, kind, press) {
    var b = el('button', 'btn btn--' + kind + ' btn--sm', text);
    b.type = 'button';
    if (press) b.addEventListener('click', press);
    return b;
  }

  function iconButton(icon, tip, kind, press) {
    var b = button('', kind, press);
    b.classList.add('btn--icon');
    b.setAttribute('title', tip);
    b.appendChild(MM.dom.icon(icon));
    return b;
  }

  // A pressed button that is working keeps the focus, so it is dimmed instead of disabled.
  function setBusy(b, text) {
    b.setAttribute('aria-disabled', text ? 'true' : 'false');
    if (text) { b.dataset.label = b.textContent; b.textContent = text; }
    else if (b.dataset.label) b.textContent = b.dataset.label;
  }
  function isBusy(b) { return b.getAttribute('aria-disabled') === 'true'; }

  function host(url) {
    try { return new URL(url).host; } catch (e) { return url; }
  }

  function state(tone, text, why) { return { tone: tone, text: text, why: why || '' }; }

  // Overview's setup list reads again what is set up.
  function changed() { document.dispatchEvent(new CustomEvent('mm:records-changed')); }

  function clock(date) {
    var at = new Date(date);
    var time = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    return at.toDateString() === new Date().toDateString() ? time : MM.dom.day(at) + ', ' + time;
  }

  /* ── form fields ── */

  // A field's label, control, help and the reason it was refused, as one `.fld`.
  function field(spec, rec) {
    var id = uid(spec.name);
    var box = el('div', 'fld');
    var label = el('label', 'fld-lbl', spec.label, { for: id });
    if (spec.optional) label.appendChild(el('span', 'opt', 'optional'));
    box.appendChild(label);

    var input;
    var control;
    if (spec.options) {
      input = el('select', 'inp');
      var now = rec ? rec[spec.name] : spec.initial;
      var known = spec.options.some(function (o) { return o.value === now; });
      // A value set elsewhere that is none of the named ones stays as it is.
      var options = known ? spec.options : spec.options.concat([{ value: now, label: String(now) }]);
      options.forEach(function (o) {
        var opt = el('option', '', o.label, { value: String(o.value) });
        if (o.value === now) opt.selected = true;
        input.appendChild(opt);
      });
      control = input;
    } else {
      input = el('input', 'inp');
      input.type = spec.type || (spec.secret ? 'password' : 'text');
      input.autocomplete = spec.secret ? 'new-password' : 'off';
      input.spellcheck = false;
      input.setAttribute('autocapitalize', 'none');
      if (spec.inputmode) input.inputMode = spec.inputmode;
      var value = spec.secret ? '' : spec.show ? spec.show(rec) : rec ? rec[spec.name] : spec.initial;
      input.value = value == null ? '' : String(value);
      var hint = typeof spec.placeholder === 'function' ? spec.placeholder(rec) : spec.placeholder;
      if (hint) input.placeholder = hint;
      control = spec.secret ? secretBox(input, spec.label)
        : spec.type === 'date' ? dateBox(input, spec.label) : input;
    }
    input.id = id;
    box.appendChild(control);

    var described = [];
    var subText = typeof spec.sub === 'function' ? spec.sub(rec) : spec.sub;
    if (subText) {
      box.appendChild(el('div', 'fld-sub', subText, { id: id + '-sub' }));
      described.push(id + '-sub');
    }
    var why = el('div', 'fld-sub is-err', null, { id: id + '-why' });
    why.hidden = true;
    box.appendChild(why);
    if (described.length) input.setAttribute('aria-describedby', described.join(' '));

    function clear() {
      why.hidden = true;
      why.textContent = '';
      input.removeAttribute('aria-invalid');
      if (described.length) input.setAttribute('aria-describedby', described.join(' '));
      else input.removeAttribute('aria-describedby');
    }
    input.addEventListener('input', clear);
    input.addEventListener('change', clear);

    return {
      spec: spec,
      node: box,
      input: input,
      why: why,
      clear: clear,
      refuse: function (reason) {
        why.textContent = reason;
        why.hidden = false;
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', [why.id].concat(described).join(' '));
      },
    };
  }

  // A password field with Show once something is typed: a saved one is never sent to the page.
  function secretBox(input, name) {
    var wrap = el('div', 'inp-wrap');
    var acts = el('span', 'inp-secret-acts');
    var reveal = el('button', 'inp-reveal', 'Show', { type: 'button', 'aria-label': 'Show ' + name });
    reveal.hidden = true;
    reveal.addEventListener('click', function () {
      var hidden = input.type === 'password';
      input.type = hidden ? 'text' : 'password';
      reveal.textContent = hidden ? 'Hide' : 'Show';
      reveal.setAttribute('aria-label', (hidden ? 'Hide ' : 'Show ') + name);
    });
    input.addEventListener('input', function () { reveal.hidden = !input.value; });
    acts.appendChild(reveal);
    wrap.appendChild(input);
    wrap.appendChild(acts);
    return wrap;
  }

  // A date field with Clear once it holds one: not every browser's picker can empty it.
  function dateBox(input, name) {
    input.min = '2000-01-01';
    input.max = '9999-12-31';
    var wrap = el('div', 'eng-date');
    var empty = button('Clear', 'ghost', function () {
      input.value = '';
      input.dispatchEvent(new Event('input'));
      // Not the field: on a phone that opens the date picker, which fills in today.
      wrap.focus({ preventScroll: true });
    });
    wrap.tabIndex = -1;
    empty.setAttribute('aria-label', 'Clear ' + name.toLowerCase());
    function offer() { empty.hidden = !input.value; }
    input.addEventListener('input', offer);
    offer();
    wrap.appendChild(input);
    wrap.appendChild(empty);
    return wrap;
  }

  // An on/off switch with its words beside it; the words turn it too.
  function onOff(spec, rec) {
    var on = rec ? !!rec[spec.name] : spec.initial !== false;
    var id = uid(spec.name);
    var row = el('div', 'eng-switch');
    var words = el('div', 'eng-switch-txt');
    var label = el('span', 'eng-switch-lbl', spec.label, { id: id });
    words.appendChild(label);
    var attrs = { role: 'switch', tabindex: '0', 'aria-checked': String(on), 'aria-labelledby': id };
    if (spec.sub) {
      words.appendChild(el('span', 'fld-sub', spec.sub, { id: id + '-sub' }));
      attrs['aria-describedby'] = id + '-sub';
    }
    var tog = el('span', 'tog' + (on ? ' on' : ''), null, attrs);
    function flip() {
      on = !on;
      tog.classList.toggle('on', on);
      tog.setAttribute('aria-checked', String(on));
    }
    tog.addEventListener('click', flip);
    tog.addEventListener('keydown', function (e) {
      if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); }
    });
    label.addEventListener('click', function () { flip(); tog.focus(); });
    row.appendChild(words);
    row.appendChild(tog);
    return { spec: spec, node: row, value: function () { return on; } };
  }

  // What the framework says of a refused field, in the page's words.
  function reasonOf(item, spec) {
    var msg = String(item.msg || '');
    if (/^Value error, /.test(msg)) {
      msg = msg.replace(/^Value error, /, '');
      return spec.label + ' ' + msg.replace(/\.$/, '') + '.';
    }
    return spec.invalid || msg;
  }

  /* ── the form that adds or changes one ── */

  function form(cfg, rec, done, cancel) {
    var node = el('form', 'inline-form eng-form', null, {
      'aria-label': rec ? 'Edit ' + rec.name : cfg.addTitle,
    });
    node.noValidate = true;
    var fields = [];
    cfg.rows.forEach(function (specs) {
      var cls = 'fld-row' + (specs.length === 1 ? ' fld-row--full' : specs.length === 3 ? ' eng-row--3' : '');
      var line = el('div', cls);
      specs.forEach(function (spec) {
        var f = field(spec, rec);
        fields.push(f);
        line.appendChild(f.node);
      });
      node.appendChild(line);
    });
    var switches = cfg.switches.map(function (spec) { return onOff(spec, rec); });
    var group = el('div', 'eng-switches');
    switches.forEach(function (s) { group.appendChild(s.node); });
    node.appendChild(group);

    var acts = el('div', 'inline-form-actions');
    var save = el('button', 'btn btn--primary btn--sm', rec ? 'Save' : cfg.addVerb, { type: 'submit' });
    var msg = el('p', 'inline-form-msg', null, { role: 'status' });
    acts.appendChild(button('Cancel', 'ghost', cancel));
    acts.appendChild(save);
    acts.appendChild(msg);
    node.appendChild(acts);

    function say(text, err) {
      msg.textContent = text;
      msg.classList.toggle('err', !!err);
    }

    function refuseAll(detail) {
      var first = null;
      detail.forEach(function (item) {
        var loc = (item.loc || []).filter(function (p) { return typeof p === 'string'; });
        var name = loc[loc.length - 1];
        var f = fields.filter(function (x) { return x.spec.name === name; })[0];
        if (!f) return;
        f.refuse(reasonOf(item, f.spec));
        first = first || f;
      });
      return first;
    }

    node.addEventListener('submit', function (e) {
      e.preventDefault();
      if (isBusy(save)) return;
      say('');
      var body = {};
      var first = null;
      fields.forEach(function (f) {
        f.clear();
        var got = f.spec.read(f.input.value, rec, f.input);
        if (got.error) { f.refuse(got.error); first = first || f; return; }
        if (!got.skip) body[f.spec.name] = got.value;
      });
      switches.forEach(function (s) { body[s.spec.name] = s.value(); });
      if (first) {
        say('Check the marked field.', true);
        MM.dom.refuse(first.input, first.why);
        return;
      }
      if (!rec && cfg.addFields) Object.keys(cfg.addFields).forEach(function (k) { body[k] = cfg.addFields[k]; });
      setBusy(save, 'Saving…');
      MM.reauth.run(function () {
        return rec ? MM.api.put(cfg.url + '/' + rec.id, body) : MM.api.post(cfg.url, body);
      }).then(function (got) {
        setBusy(save, '');
        done(got[cfg.one]);
      }, function (err) {
        setBusy(save, '');
        if (err && err.error === 'reauth_cancelled') return;
        var detail = err && err.data && err.data.detail;
        var refused = Array.isArray(detail) && refuseAll(detail);
        if (refused) {
          say('Check the marked field.', true);
          MM.dom.refuse(refused.input, refused.why);
          return;
        }
        say(MM.api.messageOf(err, 'Couldn’t save it. Try again.'), true);
        MM.settings.rows.reveal(msg);
      });
    });
    node.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); cancel(); }
    });

    return {
      node: node,
      focus: function () { fields[0].input.focus({ preventScroll: true }); },
    };
  }

  /* ── reading what was typed ── */

  function text(required) {
    return function (value) {
      value = value.trim();
      if (!value && required) return { error: required };
      return { value: value };
    };
  }

  // Blank keeps what is saved; a new record needs one.
  function secret(required) {
    return function (value, rec) {
      if (!value) return rec || !required ? { skip: true } : { error: required };
      return { value: value };
    };
  }

  // A whole number from *min* to *max*. Blank is *blank*: an error to show, or 'clear', which
  // leaves it out of a new record and clears it on a saved one.
  function whole(min, max, blank) {
    return function (value, rec) {
      value = value.trim();
      if (!value) {
        if (blank === 'clear') return rec ? { value: null } : { skip: true };
        return { error: blank };
      }
      var n = Number(value);
      if (!/^-?\d+$/.test(value) || n < min || n > max) {
        return { error: 'Type a whole number from ' + min + ' to ' + max.toLocaleString('en-GB') + '.' };
      }
      return { value: n };
    };
  }

  function chosen(value) { return { value: Number(value) }; }

  // A half-typed date reads as blank, which would clear the saved one, so it is refused.
  function day(value, rec, input) {
    var v = input.validity;
    if (v.badInput) return { error: 'Type the whole date, or delete it.' };
    if (v.rangeUnderflow || v.rangeOverflow) return { error: 'Type the year in full, such as 2028.' };
    if (!value) return rec ? { value: null } : { skip: true };
    return { value: value };
  }

  /* ── the list ── */

  function start(cfg) {
    var list = null;
    var loading = null;

    function addButton() { return document.getElementById(cfg.addId); }
    function addFold() { return document.getElementById(cfg.foldId); }

    function load(focusId) {
      if (!list) return Promise.resolve();
      var at = list;
      var asked = loading = MM.api.get(cfg.url).then(function (got) {
        if (asked !== loading || at !== list) return;
        show(got[cfg.many], focusId);
      }, function () {
        if (asked !== loading || at !== list) return;
        list.replaceChildren(MM.settings.rows.note('Couldn’t load the ' + cfg.plural + '.', 'err', load));
      });
      return asked;
    }

    function show(recs, focusId) {
      if (!recs.length) { showEmpty(); return; }
      if (cfg.order) recs = recs.slice().sort(cfg.order);
      var ul = el('ul', 'eng-list');
      recs.forEach(function (rec) { ul.appendChild(row(rec, recs)); });
      list.replaceChildren(ul);
      if (focusId == null) return;
      var li = ul.querySelector('[data-id="' + focusId + '"]');
      if (!li) return;
      MM.settings.rows.enter(li);
      li.querySelector('.eng-edit').focus({ preventScroll: true });
      MM.settings.rows.bringIntoView(li);
    }

    function showEmpty() {
      var box = el('div', 'eng-empty');
      box.appendChild(el('b', '', cfg.emptyTitle));
      box.appendChild(el('span', '', cfg.emptyText));
      list.replaceChildren(box);
    }

    function row(rec, all) {
      var li = el('li', 'eng-li', null, { 'data-id': String(rec.id) });
      var line = el('div', 'eng-in');
      li.appendChild(line);
      line.appendChild(cfg.tile(rec));

      var txt = el('div', 'eng-txt');
      txt.appendChild(el('span', 'eng-lbl', rec.name));
      var st = cfg.state(rec, all);
      var stLine = el('div', 'eng-st eng-st--' + st.tone);
      stLine.appendChild(el('span', 'conn-dot ' + st.tone, null, { 'aria-hidden': 'true' }));
      stLine.appendChild(el('span', '', st.text));
      txt.appendChild(stLine);
      var note = cfg.note && cfg.note(rec);
      if (note) txt.appendChild(note);
      if (st.why) txt.appendChild(el('div', 'eng-why', st.why));
      txt.appendChild(el('div', 'eng-sub', cfg.sub(rec)));
      line.appendChild(txt);

      var acts = el('div', 'eng-acts');
      var test = button('Test', 'ghost', runTest);
      test.classList.add('eng-test');
      test.setAttribute('aria-label', 'Test ' + rec.name);
      var edit = iconButton('i-pencil', 'Edit', 'ghost', toggleEdit);
      edit.classList.add('eng-edit');
      edit.setAttribute('aria-label', 'Edit ' + rec.name);
      edit.setAttribute('aria-expanded', 'false');
      var remove = iconButton('i-trash', 'Remove', 'danger', ask);
      remove.classList.add('eng-remove');
      remove.setAttribute('aria-label', 'Remove ' + rec.name);
      acts.appendChild(test);
      acts.appendChild(edit);
      acts.appendChild(remove);
      line.appendChild(acts);

      var result = el('div', 'eng-result', null, { role: 'status' });
      li.appendChild(result);

      var fold = el('div', 'setg-fold is-shut', null, { id: uid('edit') });
      fold.hidden = true;
      var inner = el('div', 'setg-fold-inner');
      fold.appendChild(inner);
      li.appendChild(fold);
      edit.setAttribute('aria-controls', fold.id);

      function runTest() {
        if (isBusy(test)) return;
        setBusy(test, 'Testing…');
        result.replaceChildren();
        MM.api.post(cfg.url + '/' + rec.id + '/test').then(function (got) {
          drawResult(cfg.result(got, true));
        }, function (err) {
          if (err && err.status === 429) {
            drawResult([{ level: 'problem', text: MM.api.messageOf(err, 'Too many tests. Try again in a minute.') }]);
            return;
          }
          var data = err && err.data;
          if (data && data.error === 'test_failed') { drawResult(cfg.result(data, false)); return; }
          drawResult([{ level: 'problem', text: MM.api.messageOf(err, 'Couldn’t run the test. Try again.') }]);
        }).then(function () {
          setBusy(test, '');
        });
      }

      function drawResult(lines) {
        var ul = el('ul', 'eng-checks');
        lines.forEach(function (l) {
          var item = el('li', 'eng-check eng-check--' + l.level);
          item.appendChild(MM.dom.icon(CHECK_ICON[l.level] || 'i-circle-info'));
          item.appendChild(el('span', 'sr-only', CHECK_WORD[l.level] + ': '));
          item.appendChild(el('span', 'eng-check-txt', l.text));
          if (l.level === 'slower') item.appendChild(el('span', 'eng-tag', 'Slower', { 'aria-hidden': 'true' }));
          ul.appendChild(item);
        });
        result.replaceChildren(ul);
      }

      function toggleEdit() {
        if (MM.settings.rows.isOpen(fold)) { closeEdit(); return; }
        var f = form(cfg, rec, function (saved) {
          window.UIFeedback.success(saved.name + ' is saved.');
          changed();
          MM.settings.rows.close(fold, function () { load(saved.id); });
        }, closeEdit);
        inner.replaceChildren(f.node);
        edit.setAttribute('aria-expanded', 'true');
        MM.settings.rows.openInView(fold);
        f.focus();
      }

      function closeEdit() {
        edit.setAttribute('aria-expanded', 'false');
        var held = MM.dom.focusStillIn(fold);
        MM.settings.rows.close(fold, function () { inner.replaceChildren(); });
        if (held) edit.focus({ preventScroll: true });
      }

      function ask() {
        var shown = li.querySelector('.eng-sure');
        if (shown) { shown.querySelector('.btn--ghost').focus(); return; }
        var sure = el('div', 'eng-sure', null, { role: 'alertdialog', 'aria-label': 'Remove ' + rec.name + '?' });
        var words = el('p', '', cfg.removeWords(rec), { id: uid('sure') });
        sure.setAttribute('aria-describedby', words.id);
        var no = button('Cancel', 'ghost', cancel);
        var yes = button(cfg.removeVerb, 'danger', go);
        var status = el('p', 'eng-err', null, { role: 'alert' });
        var two = el('div');
        two.appendChild(no);
        two.appendChild(yes);
        sure.appendChild(words);
        sure.appendChild(two);
        sure.appendChild(status);

        function cancel() {
          sure.remove();
          remove.focus();
        }
        function go() {
          if (isBusy(yes)) return;
          setBusy(yes, 'Removing…');
          MM.api.delete(cfg.url + '/' + rec.id).catch(function (err) {
            // Gone already is what was asked for.
            if (err.error !== 'not_found') throw err;
          }).then(function () {
            MM.settings.rows.leave(li, {
              focusSelector: '.eng-remove',
              fallback: list,
              done: function () { if (!list.querySelector('.eng-li')) showEmpty(); },
            });
            window.UIFeedback.success(rec.name + ' is removed.');
            changed();
          }, function (err) {
            setBusy(yes, '');
            status.textContent = MM.api.messageOf(err, 'Couldn’t remove it. Try again.');
          });
        }
        sure.addEventListener('keydown', function (e) {
          if (e.key === 'Escape') { e.preventDefault(); cancel(); }
        });
        li.insertBefore(sure, result);
        no.focus();
      }

      return li;
    }

    function toggleAdd() {
      var fold = addFold();
      var btn = addButton();
      if (MM.settings.rows.isOpen(fold)) { closeAdd(); return; }
      var f = form(cfg, null, function (saved) {
        window.UIFeedback.success(saved.name + ' is added.');
        changed();
        btn.setAttribute('aria-expanded', 'false');
        MM.settings.rows.close(fold, function () { fold.firstElementChild.replaceChildren(); });
        load(saved.id);
      }, closeAdd);
      fold.firstElementChild.replaceChildren(f.node);
      btn.setAttribute('aria-expanded', 'true');
      MM.settings.rows.openInView(fold);
      f.focus();
    }

    function closeAdd() {
      var fold = addFold();
      var btn = addButton();
      btn.setAttribute('aria-expanded', 'false');
      var held = MM.dom.focusStillIn(fold);
      MM.settings.rows.close(fold, function () { fold.firstElementChild.replaceChildren(); });
      if (held) btn.focus({ preventScroll: true });
    }

    // Wires what the pane has put in the page, once for each time it was put there.
    function mount() {
      var now = document.getElementById(cfg.listId);
      if (!now || now === list) return !!now;
      list = now;
      var btn = addButton();
      btn.setAttribute('aria-expanded', 'false');
      btn.setAttribute('aria-controls', cfg.foldId);
      btn.addEventListener('click', toggleAdd);
      return true;
    }

    mount();
    document.addEventListener('mm:you-shown', function (e) {
      var d = e.detail || {};
      // A form left open keeps what was typed in it.
      if (d.group === 'settings' && d.view === cfg.view && mount() && !list.querySelector('.eng-form')) load();
    });
  }

  var CHECK_ICON = { ok: 'i-circle-check', problem: 'i-circle-exclamation', slower: 'i-triangle-exclamation' };
  var CHECK_WORD = { ok: 'OK', problem: 'Problem', slower: 'Slower' };

  MM.settings.engineRecords = {
    start: start,
    state: state,
    host: host,
    clock: clock,
    read: { text: text, secret: secret, whole: whole, chosen: chosen },
  };

  /* ── the indexers ── */

  function indexerState(x, all) {
    var s = x.status || {};
    var why = s.last_failure_reason || '';
    if (!x.enabled) return state('off', 'Turned off');
    if (s.disabled_until && new Date(s.disabled_until) > new Date()) {
      var others = all.some(function (o) { return o.id !== x.id && o.enabled; });
      var next = 'mediaman tries it again at ' + clock(s.disabled_until) + (others ? ' and uses the other indexers meanwhile.' : '.');
      return state('warn', 'Disabled until ' + clock(s.disabled_until), why ? why + ' ' + next : next);
    }
    if (s.failure_count > 0) {
      return state('warn', 'Failing, ' + (s.failure_count === 1 ? 'once' : s.failure_count + ' times') + ' in a row', why);
    }
    return state('ok', 'Healthy');
  }

  function indexerSub(x) {
    var uses = x.rss_enabled && x.search_enabled ? 'RSS and search'
      : x.rss_enabled ? 'RSS only' : x.search_enabled ? 'Search only' : 'Neither RSS nor search';
    var parts = [host(x.base_url), 'Priority ' + x.priority, uses];
    var limits = [];
    if (x.daily_query_limit) limits.push(x.daily_query_limit.toLocaleString('en-GB') + ' searches');
    if (x.daily_grab_limit) limits.push(x.daily_grab_limit.toLocaleString('en-GB') + ' grabs');
    if (limits.length) parts.push(limits.join(', ') + ' a day');
    return parts.join(' · ');
  }

  // Nothing without a date; a warning in its last 30 days, when admins are mailed too.
  function indexerExpiry(x) {
    if (!x.expires_on) return null;
    var date = new Date(x.expires_on).toLocaleDateString('en-GB',
      { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
    var left = x.expires_in;
    if (left < 0) return el('div', 'eng-tag eng-tag--err eng-expiry', 'Expired ' + date);
    if (left > 30) return el('div', 'eng-sub', 'Expires ' + date);
    var when = left === 0 ? 'today' : left === 1 ? '1 day left' : left + ' days left';
    return el('div', 'eng-tag eng-expiry', 'Expires ' + date + ' · ' + when);
  }

  function categories(value) {
    var words = value.split(/[\s,]+/).filter(Boolean);
    if (!words.every(function (w) { return /^\d{1,5}$/.test(w); })) {
      return { error: 'Type category numbers, such as 2000, 5000.' };
    }
    return { value: words.map(Number) };
  }

  function indexerTile() {
    var tile = el('span', 'eng-ico', null, { 'aria-hidden': 'true' });
    tile.appendChild(MM.dom.icon('i-magnifying-glass'));
    return tile;
  }

  start({
    url: '/api/engine/indexers',
    view: 'settings/indexers',
    listId: 'indexer-list',
    addId: 'btn-add-indexer',
    foldId: 'indexer-add-fold',
    many: 'indexers',
    one: 'indexer',
    plural: 'indexers',
    addTitle: 'Add an indexer',
    addVerb: 'Add indexer',
    removeVerb: 'Remove indexer',
    emptyTitle: 'No indexers yet',
    emptyText: 'Add a Newznab indexer for the engine to search.',
    tile: indexerTile,
    state: indexerState,
    sub: indexerSub,
    note: indexerExpiry,
    order: function (a, b) { return a.priority - b.priority || a.name.localeCompare(b.name); },
    removeWords: function (x) {
      return 'Remove ' + x.name + '? The engine stops searching it, and its saved key is deleted.';
    },
    result: function (got) {
      return [{ level: got.ok ? 'ok' : 'problem', text: got.message || (got.ok ? 'It works.' : 'It failed.') }];
    },
    rows: [
      [
        { name: 'name', label: 'Name', placeholder: 'e.g. Example indexer', read: text('Give it a name.') },
        { name: 'base_url', label: 'URL', placeholder: 'https://indexer.example', inputmode: 'url',
          read: text('Type the indexer’s address.') },
      ],
      [
        { name: 'api_path', label: 'API path', initial: '/api', placeholder: '/api',
          sub: 'Most indexers use /api.', read: text('Type the API path, such as /api.') },
        { name: 'api_key', label: 'API key', secret: true,
          placeholder: function (x) { return x && x.has_key ? '••••••••••••' : 'API key'; },
          sub: function (x) { return x && x.has_key ? 'Leave blank to keep the saved key.' : ''; },
          read: secret('Type the API key.') },
      ],
      [
        { name: 'categories', label: 'Categories', optional: true, placeholder: 'e.g. 2000, 5000',
          show: function (x) { return x ? x.categories.join(', ') : ''; },
          sub: 'Newznab category numbers. Leave blank for the usual movie, TV and anime ones.',
          read: categories },
        { name: 'priority', label: 'Priority', initial: 25, inputmode: 'numeric',
          sub: '1 to 50. Lower is searched first and wins a tie.', read: whole(1, 50, 'Type a priority from 1 to 50.') },
      ],
      [
        { name: 'daily_query_limit', label: 'Searches a day', optional: true, inputmode: 'numeric',
          placeholder: 'No limit', read: whole(1, 1000000, 'clear') },
        { name: 'daily_grab_limit', label: 'Grabs a day', optional: true, inputmode: 'numeric',
          placeholder: 'No limit', read: whole(1, 1000000, 'clear') },
      ],
      [
        { name: 'expires_on', label: 'Expiry date', optional: true, type: 'date',
          sub: 'Admins are emailed 30, 14 and 7 days before.', read: day },
      ],
    ],
    switches: [
      { name: 'rss_enabled', label: 'RSS', sub: 'Pick up new releases from its feed.' },
      { name: 'search_enabled', label: 'Search', sub: 'Search it for what is wanted.' },
      { name: 'enabled', label: 'Enabled', sub: 'Off keeps it saved but unused.' },
    ],
  });
})();
