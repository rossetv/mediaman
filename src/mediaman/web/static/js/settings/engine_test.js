/**
 * settings/engine_test.js — the Engine section: Test the engine, what stands in its way, and
 * the shadow check.
 *
 * Test the engine starts a run on one small release and shows its steps as they go, asking
 * every 2 seconds while it runs and the section is on show. The health list and the shadow
 * check are read each time the section is shown. Everything a route sends back is set as
 * text: release names come from indexers.
 *
 * Starts itself when its script loads, like the other engine sections.
 *
 * Cross-module dependencies:
 *   MM.api, MM.dom, MM.settings.rows
 */
(function () {
  'use strict';

  var VIEW = 'settings/engine';
  var POLL_MS = 2000;
  var PER_PAGE = 20;

  var el = window.MM.dom.el;
  function byId(id) { return document.getElementById(id); }

  var shown = false;
  var runId = null;
  var timer = null;
  var view = { days: 7, verdict: null, page: 1 };
  var asked = 0;

  /* ── a radio group of buttons ── */

  function segValue(seg) {
    var on = seg.querySelector('[aria-checked="true"]');
    return on ? on.dataset.value : null;
  }

  function wireSeg(seg, change) {
    var buttons = Array.prototype.slice.call(seg.querySelectorAll('.eng-seg-b'));
    function pick(b, focus) {
      buttons.forEach(function (x) {
        var on = x === b;
        x.setAttribute('aria-checked', on ? 'true' : 'false');
        x.tabIndex = on ? 0 : -1;
      });
      seg.style.setProperty('--i', buttons.indexOf(b));
      if (focus) b.focus();
      if (change) change(b.dataset.value);
    }
    buttons.forEach(function (b, i) {
      if (b.getAttribute('aria-checked') === 'true') seg.style.setProperty('--i', i);
      b.addEventListener('click', function () { if (b.getAttribute('aria-checked') !== 'true') pick(b); });
      b.addEventListener('keydown', function (e) {
        var step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
        if (!step) return;
        e.preventDefault();
        pick(buttons[(i + step + buttons.length) % buttons.length], true);
      });
    });
  }

  /* ── Test the engine ── */

  var STEP_ICON = {
    pending: 'i-minus', running: 'i-rotate-right', ok: 'i-circle-check', problem: 'i-circle-exclamation',
  };
  var STEP_WORD = { pending: 'Waiting', running: 'Working', ok: 'Done', problem: 'Problem' };

  function drawRun(run) {
    var list = byId('engine-test-steps');
    if (!list) return;
    list.hidden = false;
    list.replaceChildren.apply(list, run.steps.map(function (s) {
      var li = el('li', 'eng-step eng-step--' + s.state);
      li.appendChild(MM.dom.icon(STEP_ICON[s.state] || 'i-minus'));
      var words = el('div', 'eng-step-txt', [
        el('span', 'eng-step-name', s.name),
        el('span', 'sr-only', ' (' + (STEP_WORD[s.state] || s.state) + ')'),
      ]);
      if (s.text) words.appendChild(el('span', 'eng-step-sub', s.text));
      li.appendChild(words);
      return li;
    }));
    var go = byId('btn-engine-test');
    if (go) {
      go.setAttribute('aria-disabled', run.running ? 'true' : 'false');
      go.textContent = run.running ? 'Running…' : 'Run test';
    }
  }

  function stopPolling() {
    if (timer) clearTimeout(timer);
    timer = null;
  }

  function poll() {
    stopPolling();
    if (!runId || !shown) return;
    var id = runId;
    MM.api.get('/api/engine/test-run/' + encodeURIComponent(id)).then(function (got) {
      if (id !== runId) return;
      drawRun(got.run);
      if (got.run.running) timer = setTimeout(poll, POLL_MS);
      else runId = null;
    }, function (err) {
      if (id !== runId) return;
      var status = err && err.status;
      // A blip in the connection or the server should not end the watch on a run still going;
      // a refusal will not change, as when mediaman restarted and forgot the run.
      if (!(status >= 400 && status < 500)) { timer = setTimeout(poll, POLL_MS); return; }
      runId = null;
      var go = byId('btn-engine-test');
      if (go) { go.setAttribute('aria-disabled', 'false'); go.textContent = 'Run test'; }
      var why = byId('engine-test-why');
      if (why) why.textContent = 'The test can no longer be followed, as mediaman restarted or you were signed out. Run it again.';
    });
  }

  function follow(run) {
    runId = run.run_id;
    drawRun(run);
    if (run.running) timer = setTimeout(poll, POLL_MS);
    else runId = null;
  }

  function startRun(e) {
    if (e) e.preventDefault();
    var go = byId('btn-engine-test');
    var input = byId('engine-test-title');
    var why = byId('engine-test-why');
    if (!go || go.getAttribute('aria-disabled') === 'true') return;
    var title = input.value.trim();
    why.textContent = '';
    input.removeAttribute('aria-invalid');
    if (!title) {
      why.textContent = 'Type a title to test with.';
      input.setAttribute('aria-invalid', 'true');
      input.focus();
      return;
    }
    var kind = segValue(document.querySelector('[data-eng-seg="kind"]')) || 'tv';
    go.setAttribute('aria-disabled', 'true');
    go.textContent = 'Starting…';
    MM.api.post('/api/engine/test-run', { title: title, kind: kind }).then(function (got) {
      follow(got.run);
    }, function (err) {
      go.setAttribute('aria-disabled', 'false');
      go.textContent = 'Run test';
      var data = err && err.data;
      if (err && err.status === 409 && data && data.run) { follow(data.run); return; }
      // A refused start leaves no run to show; the last run's steps would sit under the refusal.
      var steps = byId('engine-test-steps');
      steps.hidden = true;
      steps.replaceChildren();
      if (err && err.status === 422 && !(data && data.error === 'not_ready')) {
        why.textContent = 'Type a title of at most 200 letters, on one line.';
        return;
      }
      why.textContent = MM.api.messageOf(err, 'Couldn’t start the test. Try again.');
    });
  }

  /* ── what stands in its way ── */

  // A title's held downloads in one line: a show's by its episodes, a film's by its name.
  function heldLine(h) {
    var eps = h.episodes, what = h.title;
    if (eps.length) {
      var named = eps.length > 3 ? eps.slice(0, 2).join(', ') + ' and ' + (eps.length - 2) + ' more'
        : eps.length > 1 ? eps.slice(0, -1).join(', ') + ' and ' + eps[eps.length - 1] : eps[0];
      what = named + ' of ' + h.title;
    }
    return what + ': ' + h.reason;
  }

  function loadHealth() {
    var box = byId('engine-health');
    if (!box) return Promise.resolve();
    return MM.api.get('/api/engine/health').then(function (got) {
      var lines = got.problems.concat(got.held.map(heldLine));
      if (!lines.length) {
        box.replaceChildren(el('div', 'eng-fine', [MM.dom.icon('i-circle-check'), el('span', '', 'No problems')]));
        return;
      }
      var ul = el('ul', 'eng-checks eng-checks--flush');
      lines.forEach(function (p) {
        ul.appendChild(el('li', 'eng-check eng-check--problem', [
          MM.dom.icon('i-circle-exclamation'), el('span', 'eng-check-txt', p),
        ]));
      });
      var parts = [ul];
      if (got.held.length) parts.push(el('a', 'eng-held-link', 'See the held downloads', { href: '/downloads' }));
      box.replaceChildren.apply(box, parts);
    }, function () {
      box.replaceChildren(MM.settings.rows.note('Couldn’t check the engine.', 'err', loadHealth));
    });
  }

  /* ── the shadow check ── */

  var VERDICTS = [
    ['differ', 'Different picks'],
    ['engine_only', 'Only the engine'],
    ['arr_only', 'Only the arrs'],
    ['agree', 'Same pick'],
  ];
  var VERDICT_WORD = {};
  VERDICTS.forEach(function (v) { VERDICT_WORD[v[0]] = v[1]; });
  var ARR_NAME = { sonarr: 'Sonarr', radarr: 'Radarr' };
  var ARR_STATE = { ok: 'connected', not_set_up: 'not set up', unreachable: 'unreachable', not_used: 'not used' };

  function drawArrs(arrs) {
    var box = byId('engine-arrs');
    box.replaceChildren.apply(box, ['sonarr', 'radarr'].map(function (name) {
      var st = arrs[name] || 'not_set_up';
      return el('span', 'eng-arr eng-arr--' + st, [
        el('span', 'conn-dot' + (st === 'ok' ? ' ok' : st === 'unreachable' ? ' err' : ''), null, { 'aria-hidden': 'true' }),
        ARR_NAME[name] + ' ' + ARR_STATE[st],
      ]);
    }));
  }

  function drawChips(counts) {
    var box = byId('engine-verdicts');
    var all = VERDICTS.reduce(function (n, v) { return n + (counts[v[0]] || 0); }, 0);
    var chips = [[null, 'All', all]].concat(VERDICTS.map(function (v) { return [v[0], v[1], counts[v[0]] || 0]; }));
    box.replaceChildren.apply(box, chips.map(function (c) {
      var b = el('button', 'eng-chip', [c[1] + ' ', el('b', '', String(c[2]))], {
        type: 'button', 'aria-pressed': view.verdict === c[0] ? 'true' : 'false', 'data-verdict': c[0] || '',
      });
      b.addEventListener('click', function () {
        if (view.verdict === c[0]) return;
        view.verdict = c[0];
        view.page = 1;
        loadShadow(true);
      });
      return b;
    }));
  }

  function episodes(list) {
    return (list || []).map(function (se) {
      return 'S' + String(se[0]).padStart(2, '0') + 'E' + String(se[1]).padStart(2, '0');
    }).join(' ');
  }

  function pick(p) {
    var meta = [p.quality, p.release_group, p.indexer, p.size_bytes ? MM.settings.rows.bytes(p.size_bytes) : '',
      episodes(p.episodes)].filter(Boolean).join(' · ');
    var box = el('div', 'eng-pick', [el('div', 'eng-pick-rel', p.release_title)]);
    if (meta) box.appendChild(el('div', 'eng-pick-meta', meta));
    if (p.reason) box.appendChild(el('div', 'eng-pick-why', p.reason));
    return box;
  }

  function side(label, picks) {
    var col = el('div', 'eng-side', [el('div', 'eng-side-lbl', label)]);
    if (!picks.length) col.appendChild(el('div', 'eng-pick-none', 'Nothing picked'));
    picks.forEach(function (p) { col.appendChild(pick(p)); });
    return col;
  }

  function shadowRow(r) {
    var name = r.title + (r.year ? ' (' + r.year + ')' : '');
    var where = r.season != null ? (r.season === 0 ? 'Specials' : 'Season ' + r.season) : '';
    return el('li', 'eng-li eng-cmp', [
      el('div', 'eng-cmp-hd', [
        el('span', 'eng-lbl', name),
        where ? el('span', 'eng-cmp-season', where) : null,
        el('span', 'eng-verdict eng-verdict--' + r.verdict, VERDICT_WORD[r.verdict] || r.verdict),
      ]),
      el('div', 'eng-sides', [
        side('Engine', r.engine),
        side(r.kind === 'movie' ? 'Radarr' : 'Sonarr', r.arr),
      ]),
    ]);
  }

  function empty(title, text) {
    return el('div', 'eng-empty', [el('b', '', title), text]);
  }

  function emptyState(got) {
    var states = ['sonarr', 'radarr'].map(function (n) { return got.arrs[n]; });
    if (states.indexOf('ok') < 0) {
      if (states.every(function (st) { return st === 'not_used'; })) {
        return empty('Nothing to compare', 'Sonarr and Radarr are not used while the engine is on, so there are no grabs of theirs to set beside the engine’s picks.');
      }
      if (states.indexOf('unreachable') >= 0) {
        var why = ['sonarr', 'radarr'].map(function (n) {
          return ARR_NAME[n] + (got.arrs[n] === 'unreachable' ? ' could not be reached' : ' is not set up');
        }).join(' and ');
        return empty('Nothing to compare', why + ', so there are no grabs to set beside the engine’s picks. Check them under Integrations.');
      }
      return empty('Nothing to compare yet', 'Set up Sonarr or Radarr under Integrations to see their grabs beside the engine’s picks.');
    }
    var span = got.days === 1 ? 'the last day' : 'the last ' + got.days + ' days';
    if (view.verdict) {
      return empty('None here', 'No title in ' + span + ' was ' + VERDICT_WORD[view.verdict].toLowerCase() + '. Pick All to see the rest.');
    }
    return empty('Nothing picked in ' + span, 'Once the engine or the arrs pick a release, it shows here.');
  }

  function drawPager(got) {
    var pager = byId('engine-pager');
    var pages = Math.max(1, Math.ceil(got.total / got.per_page));
    pager.hidden = pages <= 1;
    byId('engine-pager-at').textContent = 'Page ' + got.page + ' of ' + pages;
    byId('btn-engine-prev').disabled = got.page <= 1;
    byId('btn-engine-next').disabled = got.page >= pages;
  }

  function loadShadow(keepFocus) {
    var box = byId('engine-shadow');
    if (!box) return Promise.resolve();
    var mine = ++asked;
    var q = '?days=' + view.days + '&page=' + view.page + '&per_page=' + PER_PAGE + (view.verdict ? '&verdict=' + view.verdict : '');
    box.setAttribute('aria-busy', 'true');
    return MM.api.get('/api/engine/shadow' + q).then(function (got) {
      if (mine !== asked) return;
      box.removeAttribute('aria-busy');
      drawArrs(got.arrs);
      var held = keepFocus && document.activeElement && document.activeElement.dataset
        ? document.activeElement.dataset.verdict : null;
      drawChips(got.counts);
      if (held != null) {
        var again = byId('engine-verdicts').querySelector('[data-verdict="' + held + '"]');
        if (again) again.focus({ preventScroll: true });
      }
      if (!got.rows.length) box.replaceChildren(emptyState(got));
      else box.replaceChildren(el('ul', 'eng-list', got.rows.map(shadowRow)));
      drawPager(got);
    }, function () {
      if (mine !== asked) return;
      box.removeAttribute('aria-busy');
      box.replaceChildren(MM.settings.rows.note('Couldn’t load the shadow check.', 'err', loadShadow));
    });
  }

  /* ── wiring ── */

  var form = null;

  function mount() {
    var now = byId('engine-test-form');
    if (!now || now === form) return !!now;
    form = now;
    form.addEventListener('submit', startRun);
    byId('btn-engine-test').addEventListener('click', startRun);
    wireSeg(document.querySelector('[data-eng-seg="kind"]'));
    wireSeg(document.querySelector('[data-eng-seg="days"]'), function (v) {
      view.days = Number(v);
      view.page = 1;
      loadShadow();
    });
    byId('btn-engine-prev').addEventListener('click', function () { view.page -= 1; loadShadow(); });
    byId('btn-engine-next').addEventListener('click', function () { view.page += 1; loadShadow(); });
    return true;
  }

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    shown = d.group === 'settings' && d.view === VIEW && mount();
    if (!shown) { stopPolling(); return; }
    loadHealth();
    loadShadow();
    if (runId) poll();
  });
  document.addEventListener('mm:you-hidden', function () {
    shown = false;
    stopPolling();
  });
  mount();
})();
