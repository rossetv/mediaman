/**
 * setup/ui.js — what a part of setup is made of, the row it opens in, and what the parts know.
 * /setup and the Settings Overview draw the same parts, each in its own file beside this one.
 *
 *   MM.setup.part(name, {start(ctx) → stage, stages: {stage: function (body, data) → view}})
 *     name: 'plex', 'tmdb', 'library', 'nzbget', 'indexer' or 'title'.
 *
 *   view: {title, lead, html, acts, wire(form), submit(form, button)}, each optional.
 *     title is a heading, only where the row's own name does not say it; lead, plain words under
 *     it; html the middle; acts the buttons. All four are markup: put what came from outside
 *     through ui.esc. A button with data-go="stage" (data-dir="-1" to slide back) goes there.
 *     Enter and a type="submit" button call submit.
 *
 *   body: .name .ctx .stage .data .box
 *     go(stage, data, dir)  draws another stage; this one's timers and watchers end
 *     done(note)            the part is connected: the row shuts and the next one opens
 *     watch(fn)             fn(ctx) now and whenever ctx changes, while this stage is drawn
 *     after(ms, fn)         a timer that ends with the stage
 *     live()                → a function: is this stage still drawn? For an answer that comes late
 *     focus()               the first thing to type in or press
 *
 *   ctx: .place ('setup' or 'overview')
 *     .state        GET /api/setup/state
 *     .downloading  GET /api/engine/downloading, null where there is none to ask
 *     .job          GET /api/setup/import, null until read; followed while a job runs
 *     .lost         whether the last reload could not read the state or downloading
 *     libraries     GET /api/setup/libraries without counts, once Plex has libraries; {error} when
 *                   it was refused, null until it answers
 *     tmdb          the answer of the stored TMDB check, null until it answers
 *     first         {phase, title} of the first title, or null. The title part sets it (phase:
 *                   'waits', 'search', 'download', 'file', 'ready', 'none' or 'failed') and calls
 *                   emit(); the heading follows it
 *     reload()      → a Promise: reads all of it again, then watchers hear of it
 *     back()        → the same for a person who has been away, NZBGet read anew
 *     emit()        tells the watchers that ctx changed
 *     checking(name, work) → work; the part's row says it is being checked until the Promise
 *                   ends, however it ends. busy holds what is
 *     done(name, note), finish(to)   what the page does when a part is connected, or is left for
 *                   the address `to` (the app by default)
 *     show(name)    opens that part's row, for what is said of it elsewhere on the page
 *
 *   MM.setup.ui: esc, num, say(err, words), icon(id), tile(name), mark(state), msg, field, copy,
 *     val(form, name), refuse(form, name, why), draft(form, key) → forget, keeper(button) → back,
 *     busy(button, words) → undo,
 *     text(el, words), swap(box, node, dir, quick), still(), fine()
 *
 * Requires: core/api.js, core/dom.js.
 */
(function () {
  'use strict';

  var MM = window.MM = window.MM || {};
  var setup = MM.setup = MM.setup || {};
  var el = MM.dom.el;

  /* A job's own pace: it is followed only while one runs and the page is looked at. */
  var JOB_MS = 2000;

  var parts = {};
  setup.part = function (name, def) { parts[name] = def; };
  setup.has = function (name) { return !!parts[name]; };

  function still() { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }
  function fine() { return window.matchMedia('(pointer: fine)').matches; }

  /* ── Words and markup ── */

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function num(n) { return Number(n || 0).toLocaleString('en-GB'); }

  function say(err, words) { return MM.api.messageOf(err, words); }

  function icon(id, cls) {
    return '<svg class="ico' + (cls ? ' ' + cls : '') + '" aria-hidden="true" focusable="false"><use href="#' + id + '"></use></svg>';
  }

  var LOGOS = { plex: 'logo-plex', tmdb: 'logo-tmdb', nzbget: 'logo-nzbget', email: 'logo-email' };
  var GLYPHS = { indexer: 'i-magnifying-glass', library: 'i-film', address: 'i-globe', delete: 'i-hard-drive', off: 'i-circle-exclamation', title: 'i-film' };

  /* A service's square of colour. */
  function tile(name) {
    var inner = LOGOS[name]
      ? '<svg class="fs-logo" aria-hidden="true" focusable="false"><use href="#' + LOGOS[name] + '"></use></svg>'
      : icon(GLYPHS[name] || 'i-plug');
    return '<span class="fs-tile fs-tile--' + name + '" aria-hidden="true">' + inner + '</span>';
  }

  /* What a row or a check shows of its state: 'ok', 'now', 'bad', 'wait' (not looked at yet) or ''. */
  function mark(state) {
    var inner = state === 'ok' ? icon('i-check-draw', 'fs-mark__tick') + '<span class="sr-only">Done</span>'
      : state === 'now' ? '<span class="btn-spinner" aria-hidden="true"></span><span class="sr-only">Checking</span>'
        : state === 'bad' ? '<span aria-hidden="true">!</span><span class="sr-only">Needs you</span>'
          : state === 'wait' ? '<span class="sr-only">Not checked</span>' : '';
    return '<span class="fs-mark is-' + state + '">' + inner + '</span>';
  }

  /* A boxed sentence. kind: 'bad' (read out at once), 'warn', 'ok' or 'now' (with a spinner). */
  function msg(words, sub, kind) {
    kind = kind || 'bad';
    var lead = kind === 'now' ? '<span class="btn-spinner" aria-hidden="true"></span>'
      : icon(kind === 'ok' ? 'i-circle-check' : 'i-circle-exclamation');
    return '<div class="fs-msg is-' + kind + '" role="' + (kind === 'bad' ? 'alert' : 'status') + '">' + lead +
      '<div><b>' + words + '</b>' + (sub ? '<span>' + sub + '</span>' : '') + '</div></div>';
  }

  var uid = 0;

  /**
   * A field with its label and, under it, its help or in the same place what was refused.
   * o: {name, label (markup), help, type, value, placeholder, mono, autocomplete, inputmode, error}.
   * A secret (type password) is the product's password box with its eye.
   */
  function field(o) {
    var id = 'fs-f' + (++uid);
    var secret = o.type === 'password';
    var input = '<input class="inp' + (o.mono ? ' inp--mono' : '') + (secret ? ' pwd-inp' : '') + '" id="' + id + '" name="' + o.name +
      '" type="' + (o.type || 'text') + '" value="' + esc(o.value) + '" placeholder="' + esc(o.placeholder) +
      '" autocomplete="' + (o.autocomplete || 'off') + '" autocapitalize="none" autocorrect="off" spellcheck="false"' +
      (o.inputmode ? ' inputmode="' + o.inputmode + '"' : '') + ' aria-describedby="' + id + 'h"' + (o.error ? ' aria-invalid="true"' : '') + '>';
    var eye = '<button type="button" class="pwd-eye" aria-pressed="false" aria-label="Show" aria-controls="' + id + '" title="Show">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path class="lid" d="M2.800 12C5.100 7.900 8.300 5.800 12 5.800s6.900 2.100 9.200 6.200c-2.300 4.100-5.500 6.200-9.200 6.200S5.100 16.100 2.800 12Z"></path>' +
      '<circle class="ball" cx="12" cy="12" r="2.800"></circle><path class="cut" pathLength="1" d="M5 5 19 19"></path><path class="slash" pathLength="1" d="M5 5 19 19"></path></svg></button>';
    return '<div class="fld fs-fld" data-field="' + o.name + '"><label class="fld-lbl" for="' + id + '">' + o.label + '</label>' +
      (secret ? '<div class="pwd-box">' + input + eye + '</div>' : input) +
      '<p class="fld-sub fs-help' + (o.error ? ' is-bad' : '') + '" id="' + id + 'h" data-help="' + esc(o.help) + '">' + esc(o.error || o.help) + '</p></div>';
  }

  /* Words to copy: the whole of them is the button. */
  function copy(words, label) {
    return '<button type="button" class="fs-copy" data-copy="' + esc(words) + '" aria-label="' + esc(label || 'Copy') + ': ' + esc(words) +
      '"><code>' + esc(words) + '</code><span class="fs-copy__st" aria-live="polite">Copy</span></button>';
  }

  function val(form, name) {
    var input = form.querySelector('[name="' + name + '"]');
    return input ? input.value.trim() : '';
  }

  /* Puts `why` under the field, marks it and goes to it; what was typed stays. */
  function refuse(form, name, why) {
    var box = form.querySelector('[data-field="' + name + '"]');
    if (!box) return;
    var input = box.querySelector('input'), help = box.querySelector('.fs-help');
    input.setAttribute('aria-invalid', 'true');
    help.classList.add('is-bad');
    help.setAttribute('role', 'alert');
    help.textContent = why;
    input.focus();
    if (input.select) input.select();
  }

  function clear(box) {
    var input = box.querySelector('input'), help = box.querySelector('.fs-help');
    if (!input || !help || !input.hasAttribute('aria-invalid')) return;
    input.removeAttribute('aria-invalid');
    help.classList.remove('is-bad');
    help.removeAttribute('role');
    help.textContent = help.getAttribute('data-help');
  }

  var drafts = {};

  /* Keeps what is typed into *form*, in the page's memory alone, so that opening another row does
     not lose it. Returns what forgets it, for when the server has taken it. */
  function draft(form, key) {
    var inputs = Array.prototype.slice.call(form.querySelectorAll('.inp'));
    var drawn = inputs.map(function (i) { return i.value; });
    var kept = drafts[key] || {};
    inputs.forEach(function (i) {
      var was = kept[i.getAttribute('name')];
      if (was !== undefined) i.value = was;
    });
    function keep() {
      var now = drafts[key] = {};
      inputs.forEach(function (i, n) { if (i.value !== drawn[n]) now[i.getAttribute('name')] = i.value; });
    }
    /* A pasted address is split into other fields as it changes, after its own last input. */
    form.addEventListener('input', keep);
    form.addEventListener('change', keep);
    return function () { delete drafts[key]; };
  }

  function unrefuse(form) { Array.prototype.forEach.call(form.querySelectorAll('.fs-fld'), clear); }

  document.addEventListener('input', function (e) {
    var box = e.target.closest && e.target.closest('.fs-fld');
    if (box) clear(box);
  });

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('[data-copy]');
    if (!btn) return;
    var words = btn.getAttribute('data-copy'), state = btn.querySelector('.fs-copy__st');
    function copied() {
      state.textContent = 'Copied';
      clearTimeout(btn.fsCopied);
      btn.fsCopied = setTimeout(function () { state.textContent = 'Copy'; }, 1600);
    }
    /* Plain http has no clipboard API: the text is selected and copied the old way. */
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(words).then(copied, function () {});
      return;
    }
    var area = el('textarea', 'sr-only', null, { readonly: '' });
    area.value = words;
    btn.after(area);
    area.select();
    try { if (document.execCommand('copy')) copied(); } catch (err) { /* The words are on the page to copy by hand. */ }
    area.remove();
    btn.focus();
  });

  /* A button held off loses the keyboard, and a question asked meanwhile cannot give it back.
     Returns what does, unless the person has moved on: call it once the button is on again. */
  function keeper(btn) {
    var held = btn === document.activeElement;
    return function () {
      var at = document.activeElement;
      if (held && (!at || at === document.body || at.closest('[role="dialog"]'))) btn.focus({ preventScroll: true });
    };
  }

  /* A button at work keeps its width. Returns what puts it back. */
  function busy(btn, words) {
    var back = keeper(btn);
    var was = Array.prototype.slice.call(btn.childNodes);
    btn.style.minWidth = btn.offsetWidth + 'px';
    btn.disabled = true;
    btn.textContent = '';
    btn.append(el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), words);
    return function () {
      btn.textContent = '';
      was.forEach(function (n) { btn.appendChild(n); });
      btn.disabled = false;
      btn.style.minWidth = '';
      back();
    };
  }

  /* Words that change in place fade, and leave their neighbours alone. */
  function text(node, words) {
    if (node.textContent === words) return;
    var first = !node.textContent;
    node.textContent = words;
    if (!first && !still() && node.animate) node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: 'ease-out' });
  }

  /* Puts `next` where the old content was: the old fades as the new comes in, and the box grows or
     shrinks to it. dir: 1 slides on, -1 back. */
  function swap(box, next, dir, quick) {
    var olds = Array.prototype.slice.call(box.children);
    var old = olds.filter(function (o) { return !o.classList.contains('is-old'); })[0];
    var plain = !old || quick || still() || !box.isConnected || !box.animate;
    var from = plain ? 0 : box.getBoundingClientRect().height;
    olds.forEach(function (o) { if (o !== old || plain) o.remove(); });
    MM.dom.placed(next);
    if (plain) {
      box.appendChild(next);
      if (old && !quick && next.animate) next.animate([{ opacity: 0 }, { opacity: 1 }], 150);
      return;
    }
    box.getAnimations().forEach(function (a) { a.cancel(); });
    old.classList.add('is-old');
    old.inert = true;
    old.querySelectorAll('[id]').forEach(function (e) { e.removeAttribute('id'); });
    box.appendChild(next);
    var to = next.offsetHeight;
    box.classList.add('is-moving');
    old.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateX(' + (-20 * (dir || 0)) + 'px)' }],
      { duration: 90, easing: 'cubic-bezier(.4,0,1,1)', fill: 'forwards' }).onfinish = function () { old.remove(); };
    next.animate([{ opacity: 0, transform: dir ? 'translateX(' + 28 * dir + 'px)' : 'translateY(4px)' }, { opacity: 1, transform: 'none' }],
      { duration: dir ? 250 : 200, delay: dir ? 75 : 60, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'backwards' });
    var grow = box.animate([{ height: from + 'px' }, { height: to + 'px' }], { duration: 250, easing: 'cubic-bezier(.32,.72,0,1)' });
    grow.onfinish = grow.oncancel = function () { if (!box.getAnimations().length) box.classList.remove('is-moving'); };
  }

  setup.ui = {
    esc: esc, num: num, say: say, icon: icon, tile: tile, mark: mark, msg: msg, field: field, copy: copy,
    val: val, refuse: refuse, draft: draft, keeper: keeper, busy: busy, text: text, swap: swap, still: still, fine: fine,
  };

  /* ── What the parts know ── */

  function running(answer) {
    var state = answer && answer.job && answer.job.state;
    return state === 'running' || state === 'applying';
  }

  /* Sets a waiting first title off at once, after a part is connected. */
  setup.lookFirst = function (ctx) {
    var first = ctx.state.first;
    /* With something still missing the server goes on holding it. A look that is refused changes
       nothing: the search runs by itself within a few minutes. */
    if (first) MM.api.post('/api/downloads/' + encodeURIComponent(first.key) + '/look', {}).catch(function () {});
  };

  setup.context = function (place) {
    var watchers = [], asked = 0, timer = 0;
    var ctx = {
      place: place, state: null, downloading: null, job: null, libraries: null, tmdb: null, first: null, busy: {},
      done: function () {},
      finish: function () {},
      show: function () {},
      on: function (fn) {
        watchers.push(fn);
        return function () { var i = watchers.indexOf(fn); if (i > -1) watchers.splice(i, 1); };
      },
      emit: function () { watchers.slice().forEach(function (fn) { fn(ctx); }); },
      checking: function (name, work) {
        function count(by) {
          ctx.busy[name] = (ctx.busy[name] || 0) + by;
          ctx.emit();
        }
        function ended() { count(-1); }
        count(1);
        work.then(ended, ended);
        return work;
      },
      /* The person is back from elsewhere, NZBGet's own settings perhaps: nothing remembered
         here or by the server is taken. */
      back: function () {
        function read() { return ctx.reload(true); }
        return MM.api.post('/api/engine/downloading/reread').then(read, read);
      },
      /* *fresh*: not an answer already in, as when something ended that no write tells of. */
      reload: function (fresh) {
        var turn = ++asked, unread = false;
        return MM.api.get('/api/setup/state').then(function (state) {
          if (!state.admin) return [state, null, null];
          /* With downloading switched off there is no such address to ask. A failed read keeps the
             last answer: the row would otherwise say a connected part is not. */
          var downloading = state.mode === 'off' ? null
            // Shared with what else on the page asks as it opens (the entry in Settings' list).
            : MM.api.get('/api/engine/downloading', fresh ? undefined : { recent: true })
              .catch(function () { unread = true; return ctx.downloading; });
          return Promise.all([state, downloading, MM.api.get('/api/setup/import').catch(function () { return ctx.job; })]);
        }).then(function (got) {
          /* An older read that answers late says nothing. */
          if (turn !== asked) return ctx;
          ctx.state = got[0];
          ctx.downloading = got[1];
          ctx.job = got[2];
          ctx.lost = unread;
          ctx.emit();
          follow();
          if (ctx.state.admin) slow(turn);
          return ctx;
        }, function (err) {
          /* What is on show is from before: the page says it could not check. */
          if (turn === asked && ctx.state) {
            ctx.lost = true;
            ctx.emit();
          }
          throw err;
        });
      },
    };
    /* What asks Plex and TMDB, which may be slow or away: the page is drawn without waiting. */
    function slow(turn) {
      function take(key, answer) {
        if (turn !== asked) return;
        ctx[key] = answer;
        ctx.emit();
      }
      /* A request that says nothing of the service leaves the last answer standing. */
      function unsure(key) {
        if (!ctx[key] || ctx[key].unchecked) take(key, { unchecked: true, message: 'mediaman didn’t answer.' });
      }
      var plex = ctx.state.plex.state;
      if (plex === 'ok' || plex === 'no_folders') {
        MM.api.get('/api/setup/libraries').then(function (answer) { take('libraries', answer); },
          function (err) {
            if (err && /^plex_(refused|unread)$/.test(err.error)) take('libraries', { error: err.error });
            else unsure('libraries');
          });
      }
      /* Asked until it has passed once: the server keeps a pass, never a failure. */
      if (ctx.state.tmdb && !(ctx.tmdb && ctx.tmdb.ok)) {
        MM.api.post('/api/settings/test/tmdb?auto=1').then(function (answer) { take('tmdb', answer); },
          function (err) {
            /* A failed test is answered 200; anything else is mediaman's own trouble. */
            if (err && err.status === 200 && err.data) take('tmdb', err.data);
            else unsure('tmdb');
          });
      }
    }
    function follow() {
      if (timer || !running(ctx.job)) return;
      timer = setTimeout(function () {
        timer = 0;
        if (document.hidden) { follow(); return; }
        MM.api.get('/api/setup/import').then(function (answer) {
          ctx.job = answer;
          if (!running(answer)) return ctx.reload(true);
          ctx.emit();
          follow();
        }).catch(follow);
      }, JOB_MS);
    }
    return ctx;
  };

  /* ── A part's content, stage by stage ── */

  function Body(name, ctx, stage, data) {
    this.name = name;
    this.ctx = ctx;
    this.stage = null;
    this.drawn = 0;
    this.ends = [];
    this.box = el('div', 'fs-swap');
    this.go(stage || parts[name].start(ctx), data);
  }

  Body.prototype.go = function (stage, data, dir) {
    var body = this, first = !this.stage;
    this.end();
    this.stage = stage;
    this.data = data || {};
    var view = parts[this.name].stages[stage](this, this.data);
    var form = el('form', 'fs-in', null, { novalidate: '' });
    form.innerHTML = (view.title ? '<h3 class="fs-h2" tabindex="-1">' + view.title + '</h3>' : '') +
      (view.lead ? '<p class="fs-lead">' + view.lead + '</p>' : '') + (view.html || '') +
      (view.acts ? '<div class="fs-acts">' + view.acts + '</div>' : '');
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      /* What the last send refused may be true no longer. */
      unrefuse(form);
      if (view.submit) view.submit(form, form.querySelector('[type="submit"]'));
    });
    var held = this.box.contains(document.activeElement) || (!!this.parked && document.activeElement === this.parked);
    swap(this.box, form, dir, first);
    if (view.wire) view.wire(form);
    form.querySelectorAll('[data-go]').forEach(function (b) {
      b.addEventListener('click', function () { body.go(b.getAttribute('data-go'), {}, Number(b.getAttribute('data-dir')) || 0); });
    });
    form.querySelectorAll('.pwd-eye').forEach(eye);
    if (held) this.focus(form);
  };

  function eye(btn) {
    var input = btn.parentNode.querySelector('input');
    /* The cursor stays in the field while its eye is pressed. */
    btn.addEventListener('mousedown', function (e) { e.preventDefault(); });
    btn.addEventListener('click', function () {
      var show = btn.getAttribute('aria-pressed') !== 'true';
      input.type = show ? 'text' : 'password';
      btn.setAttribute('aria-pressed', String(show));
      btn.title = show ? 'Hide' : 'Show';
    });
  }

  Body.prototype.done = function (note) { this.ctx.done(this.name, note); };

  Body.prototype.watch = function (fn) {
    this.ends.push(this.ctx.on(fn));
    fn(this.ctx);
  };

  Body.prototype.after = function (ms, fn) {
    var timer = setTimeout(fn, ms);
    this.ends.push(function () { clearTimeout(timer); });
  };

  Body.prototype.live = function () {
    var body = this, drawn = this.drawn;
    return function () { return body.drawn === drawn; };
  };

  Body.prototype.end = function () {
    this.drawn += 1;
    this.ends.forEach(function (off) { off(); });
    this.ends = [];
  };

  /* With a mouse, the first empty field; else what the stage names first, and never a field, which
     would bring up the keyboard unasked. */
  Body.prototype.focus = function (form) {
    form = form || this.box.lastElementChild;
    if (!form) return;
    var fields = fine() ? Array.prototype.slice.call(form.querySelectorAll('.inp')) : [];
    var first = [form.querySelector('[aria-invalid="true"]'), fields.filter(function (i) { return !i.value; })[0], fields[0], form.querySelector('[data-first]'),
      form.querySelector('.btn--primary')].concat(Array.prototype.slice.call(form.querySelectorAll('button:not([data-all])')),
      form.querySelector('a'));
    /* A button that is off takes no focus; with nothing to take it, the row's own words do, or
       outside a row the heading, and the next stage takes it from them. */
    var row = this.box.closest('.fs-item');
    var to = first.filter(function (x) { return x && !x.disabled; })[0];
    this.parked = to ? null : row ? row.querySelector('.fs-item__hd') : form.querySelector('.fs-h2');
    to = to || this.parked;
    if (to) to.focus({ preventScroll: true });
  };

  setup.Body = Body;

  /* ── A row that opens in place under its own words ── */

  /**
   * o: {name, level (of its heading), tile (markup), onPress(byPointer)}. The page opens and shuts
   * it: a press only says it was pressed.
   */
  function Row(o) {
    var row = this, level = o.level || 2;
    this.name = o.name;
    this.body = null;
    this.state = null;
    this.el = el('section', 'fs-item');
    this.el.innerHTML = '<h' + level + ' class="fs-item__h"><button type="button" class="fs-item__hd" aria-expanded="false" aria-controls="fs-row-' + o.name + '">' +
      (o.tile || tile(o.name)) + '<span class="fs-item__t"><span class="fs-item__n"></span><span class="fs-item__s"></span></span><span class="fs-item__st"></span></button></h' + level + '>' +
      '<div class="fs-fold" id="fs-row-' + o.name + '"><div class="fs-fold__in"><div class="fs-body setg-pg"></div></div></div>';
    this.hd = this.el.querySelector('.fs-item__hd');
    this.fold = this.el.querySelector('.fs-fold');
    this.hd.addEventListener('click', function (e) { o.onPress(e.detail > 0); });
  }

  /* s: {title, line, state: '', 'ok', 'now' or 'bad', bad: the line in red, act: a word in place of the arrow} */
  Row.prototype.set = function (s) {
    var line = this.el.querySelector('.fs-item__s'), state = s.state || '';
    text(this.el.querySelector('.fs-item__n'), s.title);
    /* A count that climbs is not faded at every step. */
    if (/\d of /.test(line.textContent) && /\d of /.test(s.line || '')) line.textContent = s.line;
    else text(line, s.line || '');
    line.classList.toggle('is-bad', !!s.bad);
    line.hidden = !s.line;
    var key = state || s.act || '-';
    if (this.state === key) return;
    this.state = key;
    this.el.querySelector('.fs-item__st').innerHTML = state ? mark(state)
      : s.act ? '<span class="btn-test">' + esc(s.act) + '</span>' : icon('i-chevron-down', 'fs-item__c');
  };

  Row.prototype.isOpen = function () { return this.el.classList.contains('is-open'); };

  /* o: {stage, data, quick: drawn open, with no movement} */
  Row.prototype.open = function (ctx, o) {
    o = o || {};
    if (this.body) this.body.end();
    clearTimeout(this.gone);
    this.body = new Body(this.name, ctx, o.stage, o.data);
    var slot = this.el.querySelector('.fs-body');
    slot.textContent = '';
    slot.appendChild(this.body.box);
    var item = this.el;
    if (o.quick) {
      item.classList.add('is-quick');
      requestAnimationFrame(function () { requestAnimationFrame(function () { item.classList.remove('is-quick'); }); });
    }
    item.classList.add('is-open');
    this.hd.setAttribute('aria-expanded', 'true');
  };

  Row.prototype.shut = function () {
    if (!this.isOpen()) return;
    var inside = this.fold.contains(document.activeElement);
    this.el.classList.remove('is-open');
    this.hd.setAttribute('aria-expanded', 'false');
    if (inside) this.hd.focus({ preventScroll: true });
    var body = this.body;
    this.body = null;
    if (!body) return;
    body.end();
    /* Kept until it has folded away. */
    this.gone = setTimeout(function () { body.box.remove(); }, 300);
  };

  /* Brings an opened row into view only where some of it is out of sight. */
  Row.prototype.look = function () {
    var item = this.el;
    setTimeout(function () {
      if (!item.isConnected) return;
      var r = item.getBoundingClientRect(), room = window.innerHeight;
      if (r.bottom > room - 16 || r.top < 12) {
        item.scrollIntoView({ block: r.height > room - 32 ? 'start' : 'nearest', behavior: still() ? 'auto' : 'smooth' });
      }
    }, 270);
  };

  setup.Row = Row;
})();
