/**
 * panel/downloading/core.js — indexers, NZBGet and the folders, on the Downloads page: the read,
 * where each view is drawn, what saves them and the parts they share. All of it is
 * MM.panel.downloading (D).
 *
 *   D.register(name, {draw(v), redraw(v)})   name: home, indexer, order, nzbget, library
 *
 * The home view fills [data-dl-settings] of the Downloads page; each other view fills the
 * .you-view of its place, `downloads/<name>[-<arg>]`. A view draws into v.root from D.data (the
 * body of GET /api/engine/downloading). redraw keeps what somebody has typed (D.typed(v.root)).
 *
 *   D.save({send, back, said, control, was, read, ask, still})  one change, through MM.save.through;
 *       read(data) is the value held, which back(held) puts back, and *still* has an Undo send
 *       only while ask() finds the value saved
 *   D.work(button, words, request)         a press that changes something, its button waiting
 *   D.lead(v, answer)                      what leads a view: title, words, fix, buttons
 *
 * Needs core/api.js, core/dom.js, core/reauth.js, panel/save.js, panel/parts.js,
 * settings/downloading/words.js and connect.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.panel = MM.panel || {};

  var API = '/api/engine/downloading';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  // A folder still being checked is asked about again until it answers, for about a minute.
  var AGAIN_MS = 4000;
  var AGAIN_TIMES = 15;
  // A disk that is away is asked about for as long as it is, as often as the list asks while idle.
  var AWAY_MS = 30000;
  var FOLLOW_MS = 5000;
  var PLACE = /^downloads(?:\/(indexer|order|nzbget|library)(?:-([\w-]+))?)?$/;

  var D = MM.panel.downloading = { data: null, lost: false };
  var views = {};
  var shown = null; // {name, arg, path, box, root}: the view on show
  var reads = 0; // what was asked or answered last is what shows
  var again = null; // the timer of the next ask
  var asked = 0;
  var framed = {};

  /* ── Small parts ── */

  function esc(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
  }

  function ico(name, cls) {
    return '<svg class="ico' + (cls ? ' ' + cls : '') + '" aria-hidden="true" focusable="false"><use href="#' + name + '"/></svg>';
  }

  function plural(n, word) { return n.toLocaleString('en-GB') + ' ' + word + (n === 1 ? '' : 's'); }

  function join(list) {
    return list.length < 2 ? list.join('') : list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1];
  }

  /* words.js names the places of the old settings page. */
  function place(path) { return String(path).replace(/^settings\/downloading/, 'downloads'); }

  /* Writes *html* where it differs, keeping the focus on the same control. */
  function put(el, html) {
    if (el.dlHtml === html) return;
    var had = el.contains(document.activeElement) ? document.activeElement : null;
    var name = had && ['data-act', 'data-you-go', 'data-f'].filter(function (a) { return had.hasAttribute(a); })[0];
    el.dlHtml = html;
    el.innerHTML = html;
    if (!name) return;
    var next = el.querySelector('[' + name + '="' + had.getAttribute(name) + '"]');
    if (next) next.focus({ preventScroll: true });
  }

  /* Whether somebody has typed here and not saved it. */
  function typed(root) {
    return Array.prototype.some.call(root.querySelectorAll('input'), function (input) {
      return input.hasAttribute('data-typed');
    });
  }

  document.addEventListener('input', function (e) {
    var input = e.target;
    if (input.closest && input.closest('[data-downloading]')) input.setAttribute('data-typed', '');
  });

  /* ── Reading ── */

  function said(code) { return !!D.data && (D.data.problems || []).some(function (p) { return p.code === code; }); }

  function settingUp() {
    return !!D.data && (D.data.problems || []).some(function (p) {
      return !!p.what && (p.code === 'category_missing' || p.code === 'nzbget_renames');
    });
  }

  function onShow() { return !document.hidden && MM.you.shown('downloads'); }

  function askAgain() {
    again = null;
    if (!onShow()) return;
    asked += 1;
    load();
  }

  /* What mediaman does or waits for by itself is read again while the page is looked at. */
  function lookAgain() {
    clearTimeout(again);
    again = null;
    var checking = said('folder_checking');
    if (!checking) asked = 0;
    if (!onShow()) return;
    var ms = checking && asked < AGAIN_TIMES ? AGAIN_MS : settingUp() ? FOLLOW_MS : said('library_away') ? AWAY_MS : 0;
    if (checking && asked >= AGAIN_TIMES && !D.data.gaveUp) {
      // Said once: the next read is a new body.
      D.data.gaveUp = true;
      render();
    }
    if (ms) again = setTimeout(MM.api.poll ? MM.api.poll(askAgain) : askAgain, ms);
  }

  function paint(data) {
    reads += 1;
    D.data = data;
    D.lost = false;
    name(data);
    render();
    lookAgain();
  }

  function load() {
    var mine = ++reads;
    D.lost = false;
    if (!D.data) {
      render();
      // The first view need not wait for NZBGet to show what is set up.
      MM.api.get(API + '?known=true').then(function (known) {
        if (mine !== reads || D.data || !known.checking) return;
        D.data = known;
        render();
      }, function () {});
    }
    return MM.api.get(API).then(function (data) {
      if (mine === reads) paint(data);
    }, function () {
      if (mine !== reads) return;
      D.lost = true;
      render();
    });
  }

  /* An indexer's place is titled with its name. */
  function name(data) {
    (data.indexers || []).forEach(function (row) {
      var at = 'downloads/indexer-' + row.id;
      framed[at] = String(row.name);
      MM.you.frame(at, { title: function () { return framed[at]; } });
    });
    MM.you.retitle();
  }

  /* ── Drawing ── */

  function group() { return document.querySelector('[data-you-group="downloads"]'); }

  function boxOf(path) {
    var pane = group();
    if (!pane) return null;
    if (path === 'downloads') return pane.querySelector('[data-dl-settings]');
    var exact = pane.querySelector('.you-view[data-view="' + path + '"]');
    return exact || pane.querySelector('.you-view[data-view="' + path.replace(/-[^-/]+$/, '-*') + '"]');
  }

  function rootOf(box, path) {
    var root = box.querySelector('[data-downloading]');
    if (root) return root;
    // On Downloads this stands under the posters, inside that page's own block.
    box.innerHTML = path === 'downloads' ? '<div data-downloading></div>'
      : '<div class="setg-pg stx is-in"><div class="stx__body"><section class="stx-sec is-on">' +
        '<div class="setg-block dlg" data-downloading></div></section></div></div>';
    return box.querySelector('[data-downloading]');
  }

  function waiting(v) {
    if (D.lost) {
      return '<div class="yo-group"><div class="yo-row"><span class="yo-row__label">These didn’t load.</span>' +
        '<button type="button" class="gl-btn" data-retry>Try again</button></div></div>';
    }
    return '<div class="yo-group" aria-busy="true">' + [90, 130, 110].map(function (width) {
      return '<div class="yo-row"><span class="skel skel--line" style="width:' + width + 'px"></span></div>';
    }).join('') + '</div><span class="sr-only" role="status">Loading</span>';
  }

  function render() {
    var v = shown;
    if (!v) return;
    var view = views[v.name];
    if (!D.data) {
      v.drawn = false;
      v.root.innerHTML = waiting(v);
      return;
    }
    if (view.exists && !view.exists(v)) {
      // After the step under way: the panel takes one at a time.
      setTimeout(function () { if (shown === v) MM.you.go('downloads', { replace: true }); }, 0);
      return;
    }
    var section = v.root.closest('.stx-sec');
    if (section && view.title) section.setAttribute('aria-label', view.title(v));
    if (!v.drawn) {
      v.drawn = true;
      v.root.innerHTML = '';
      view.draw(v);
    } else {
      view.redraw(v);
    }
  }

  function show(path, keep) {
    var m = PLACE.exec(path);
    var box = m && boxOf(path);
    if (!box) { shown = null; return; }
    var name = m[1] || 'home';
    if (keep && shown && shown.path === path && shown.drawn) return;
    var root = rootOf(box, path);
    shown = { name: name, arg: m[2] || null, path: path, box: box, root: root, drawn: false };
    // What was said for another place in the same view is not this one's.
    root.textContent = '';
    render();
  }

  /* ── Saving ── */

  function failed(err) {
    if (err && err.error === 'reauth_cancelled') return;
    MM.parts.say(MM.api.messageOf(err, NO_ANSWER), { error: true });
  }

  /* send and back each make a request; the page is read again after it, and ask(data) says after a
     lost answer whether the new value is stored. *was* is what the control showed before. */
  function save(how) {
    // Read as this one goes: a change made before it may not have been taken.
    var held = how.was;
    function then(request) {
      return function () { return request().then(function (got) { return load().then(function () { return got; }); }); };
    }
    var ask = how.ask && function () {
      return MM.api.get(API).then(function (data) {
        paint(data);
        return how.ask(data);
      });
    };
    return MM.save.through({
      send: then(function () {
        var now = how.read && how.read(D.data);
        if (now !== undefined) held = now;
        return how.send();
      }),
      back: how.back && then(function () { return how.back(held); }),
      said: how.said,
      undo: how.undo,
      revert: function () {
        if (how.control) how.control.set(held);
        if (how.revert) how.revert();
        render();
      },
      ask: ask,
      still: how.still && ask
    });
  }

  /* A press that changes something: its button waits, and *request* is drawn or said. */
  function work(button, words, request, done) {
    var end = MM.parts.wait(button, words);
    return request().then(function (got) {
      end(done);
      return got;
    }, function (err) {
      end();
      failed(err);
      throw err;
    });
  }

  /* Asks NZBGet, an indexer, or all of them. */
  function check(button, what) {
    var answer;
    var end = MM.parts.wait(button, 'Checking…');
    return MM.reauth.run(function () {
      return MM.api.post(API + '/check', what).catch(function (err) {
        // Removed meanwhile: the page is read again, without it.
        if (err && err.status === 404) return null;
        throw err;
      });
    }, { what: 'check now' }).then(function (data) {
      answer = data;
      return data && data.problems ? paint(data) : load();
    }).then(function () {
      var why = answer ? MM.settings.downloadingConnect.missed(D.data, what) : '';
      end(why ? undefined : 'Checked');
      if (why) MM.parts.say('Not checked. ' + why, { error: true });
    }, function (err) {
      end();
      failed(err);
    });
  }

  /* A line under *input* that says why what is in it was not taken. */
  function refuse(input, why) {
    var at = input.closest('.gl-typed, .pwd-box') || input;
    var line = input.dlSaid;
    if (!line) {
      line = input.dlSaid = MM.dom.el('div', 'st-said', null, { role: 'alert', id: 'dl-said-' + (++asked) + '-' + Date.now() });
      at.parentNode.insertBefore(line, at.nextSibling);
      input.addEventListener('input', function () {
        input.classList.remove('is-wrong');
        input.removeAttribute('aria-invalid');
        line.textContent = '';
      });
    }
    input.classList.add('is-wrong');
    input.setAttribute('aria-invalid', 'true');
    input.setAttribute('aria-describedby', line.id);
    line.replaceChildren(MM.dom.icon('i-triangle-exclamation'), MM.dom.el('span', null, why));
    var fold = input.closest('.gl-fold');
    if (fold) MM.parts.more(fold.previousElementSibling).set(true);
    input.focus();
  }

  /* ── Rows and controls ── */

  function row(label, sub, control, extra) {
    var el = MM.dom.el;
    return el('div', 'setg-row' + (extra ? ' ' + extra : ''), [
      el('div', null, [el('div', 'setg-row-lbl', label), sub && el('div', 'setg-row-sub', sub)]),
      el('div', null, control)
    ]);
  }

  function box(rows) { return MM.dom.el('div', 'yo-group', rows); }

  function heading(text) { return MM.dom.el('h3', 'yo-group__head', text); }

  /* "More" and what stands behind it, which parts.js opens. */
  function more(children, open) {
    var el = MM.dom.el;
    var button = el('button', 'gl-more', 'More', { type: 'button', 'aria-expanded': String(!!open) });
    var fold = el('div', 'gl-fold' + (open ? ' is-open' : ''), el('div', null, children));
    fold.inert = !open;
    return [button, fold];
  }

  function link(text, act) {
    return MM.dom.el('button', 'gl-link', text, { type: 'button', 'data-changes': '', 'data-act': act });
  }

  function mark(control, f) {
    var at = control.el.querySelector('input') || control.el;
    at.setAttribute('data-f', f);
    return control;
  }

  /* A switch that saves at once: PUT {key: on} to *url*. */
  function toggle(url, key, label, on, read) {
    var control = mark(MM.controls.toggle({
      label: label, value: on,
      onChange: saving(url, key, on, function () { return control; }, read)
    }), key);
    return control.el;
  }

  /* What a control does at each change. What it showed before moves along with it, so that the
     Undo of a second change puts back what the first one saved. */
  function saving(url, key, was, control, read, wire) {
    wire = wire || function (v) { return v; };
    return function (next) {
      var from = was;
      was = next;
      var shows = { set: function (v) { was = v; control().set(v); } };
      set(url, key, wire(next), wire(from), shows, read);
    };
  }

  /* One value of a record: PUT {key: value}, with Undo. read(data) is the value the server holds. */
  function set(url, key, value, was, control, read, said) {
    function put(v) {
      var body = {};
      body[key] = v;
      return function () { return MM.api.put(url, body); };
    }
    return save({
      send: put(value), back: function (held) { return put(held)(); },
      control: control, was: was, read: read, said: said, still: true,
      ask: read && function (data) { return JSON.stringify(read(data)) === JSON.stringify(value); }
    });
  }

  /* A text with Save beside it, shown once it differs. */
  function field(f, label, value, onSave, type) {
    var control = mark(MM.controls.field({ label: label, value: value, type: type, onSave: onSave }), f);
    control.el.querySelector('input').classList.add('dl-wide');
    return control;
  }

  /* ── What leads a view ── */

  function actHtml(act) {
    var cls = 'gl-btn' + (act[2] === 'primary' ? ' gl-btn--main' : '');
    var verb = act[0].split(':')[0];
    if (verb === 'go') {
      return '<button type="button" class="' + cls + '" data-you-go="' + esc(place(act[0].slice(3))) + '">' + esc(act[1]) + '</button>';
    }
    if (verb === 'visit') {
      var url = D.data.nzbget && D.data.nzbget.url;
      return /^https?:\/\//i.test(url || '') ? '<a class="' + cls + '" href="' + esc(url) +
        '" target="_blank" rel="noopener noreferrer">' + esc(act[1]) + '</a>' : '';
    }
    return '<button type="button" class="' + cls + '" data-changes data-act="' + esc(act[0]) + '">' + esc(act[1]) + '</button>';
  }

  /* *a*: {key, tone, title, text: [lines], form, acts, test} or null. Drawn part by part, so what
     is typed into its field stays while the rest moves on. */
  function lead(box, a) {
    if (!a) {
      box.hidden = true;
      box.removeAttribute('data-key');
      box.innerHTML = '';
      return;
    }
    box.hidden = false;
    var had = box.contains(document.activeElement);
    if (box.getAttribute('data-key') !== a.key) {
      box.setAttribute('data-key', a.key);
      box.innerHTML = '<div class="gl-lead gl-lead--act"><div><h3 tabindex="-1"></h3><div data-text></div>' +
        '<div data-fix></div><div data-acts></div></div><div data-side></div></div>';
      if (a.form) box.querySelector('[data-fix]').appendChild(D.fix(a.form));
    }
    var title = box.querySelector('h3');
    title.textContent = a.title;
    title.classList.toggle('gl-amber', a.tone === 'bad' || a.tone === 'care');
    put(box.querySelector('[data-text]'), (a.text || []).filter(Boolean).map(function (line) {
      return '<p>' + esc(line) + '</p>';
    }).join(''));
    put(box.querySelector('[data-acts]'), a.acts && a.acts.length
      ? '<div class="dl-acts">' + a.acts.map(actHtml).join('') + '</div>' : '');
    put(box.querySelector('[data-side]'), a.test
      ? '<button type="button" class="gl-btn" data-changes data-act="test">Test</button>' : '');
    box.dlTest = a.test || null;
    if (had && !box.contains(document.activeElement)) title.focus({ preventScroll: true });
  }

  /* The presses every lead has; *true* where this was one of them. */
  function press(v, button) {
    var act = button.getAttribute('data-act');
    var colon = act.indexOf(':');
    var verb = colon < 0 ? act : act.slice(0, colon);
    var arg = colon < 0 ? '' : act.slice(colon + 1);
    if (verb === 'test') {
      check(button, button.closest('[data-key]').dlTest);
    } else if (verb === 'check') {
      var at = arg.split(':');
      check(button, at[1] ? { what: at[0], id: Number(at[1]) } : { what: at[0] });
    } else if (verb === 'resume') {
      work(button, 'Resuming…', function () {
        return MM.reauth.run(function () { return MM.api.post(API + '/resume', {}); }, { what: 'resume NZBGet' })
          .then(function (got) { return load().then(function () { return got; }); });
      }).then(function (got) {
        // NZBGet took the Resume and is paused all the same.
        var paused = (got.problems || []).filter(function (p) {
          return p.code === 'nzbget_paused' && p.what !== 'space' && p.what !== 'post';
        })[0];
        if (paused) MM.parts.say(MM.settings.downloadingWords.problem(paused, got, { again: true }).todo, { error: true });
      }).catch(function () {});
    } else if (verb === 'switch-nzb' || verb === 'switch-idx') {
      var row = verb === 'switch-idx' && (D.data.indexers || []).filter(function (i) { return i.id === Number(arg); })[0];
      var url = verb === 'switch-nzb' ? '/api/engine/clients/' + D.data.nzbget.id : '/api/engine/indexers/' + arg;
      var body = { enabled: true };
      if (row && !row.search_enabled && !row.rss_enabled) body.search_enabled = body.rss_enabled = true;
      work(button, 'Switching on…', function () {
        return MM.reauth.run(function () { return MM.api.put(url, body); }, { what: 'switch it on' }).then(load);
      }).catch(function () {});
    } else {
      return false;
    }
    return true;
  }

  document.addEventListener('click', function (e) {
    var v = shown;
    if (!v || !e.target.closest) return;
    var button = e.target.closest('[data-downloading] [data-act], [data-downloading] [data-retry]');
    if (!button || !v.root.contains(button) || button.getAttribute('aria-disabled') === 'true') return;
    if (button.hasAttribute('data-retry')) { load(); return; }
    if (!press(v, button) && views[v.name].press) views[v.name].press(v, button);
  });

  /* ── The pane ── */

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'downloads') { shown = null; return; }
    // Each visit has its own minute.
    asked = 0;
    show(d.path, !!(d.again || d.back));
    if (shown) load();
  });
  document.addEventListener('mm:you-hidden', function (e) {
    if (!e.detail || e.detail.group !== 'downloads') return;
    shown = null;
    clearTimeout(again);
  });
  document.addEventListener('visibilitychange', function () { lookAgain(); });

  Object.assign(D, {
    register: function (name, view) { views[name] = view; },
    current: function () { return shown; },
    row: row,
    box: box,
    heading: heading,
    more: more,
    link: link,
    mark: mark,
    toggle: toggle,
    saving: saving,
    set: set,
    field: field,
    reload: load,
    paint: paint,
    render: render,
    save: save,
    work: work,
    check: check,
    failed: failed,
    refuse: refuse,
    lead: lead,
    press: press,
    put: put,
    typed: typed,
    place: place,
    esc: esc,
    ico: ico,
    plural: plural,
    join: join
  });
})();
