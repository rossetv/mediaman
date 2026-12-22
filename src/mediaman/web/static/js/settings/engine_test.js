/**
 * settings/engine_test.js — the Engine section: Test the engine, and what stands in its way.
 *
 * Test the engine starts a run on one small release and shows its steps as they go, asking
 * every 2 seconds while it runs and the section is on show. The health list is read each time
 * the section is shown. Everything a route sends back is set as text: release names come from
 * indexers.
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

  var el = window.MM.dom.el;
  function byId(id) { return document.getElementById(id); }

  var shown = false;
  var runId = null;
  var timer = null;

  /* ── a radio group of buttons ── */

  function segValue(seg) {
    var on = seg.querySelector('[aria-checked="true"]');
    return on ? on.dataset.value : null;
  }

  function wireSeg(seg) {
    var buttons = Array.prototype.slice.call(seg.querySelectorAll('.eng-seg-b'));
    function pick(b, focus) {
      buttons.forEach(function (x) {
        var on = x === b;
        x.setAttribute('aria-checked', on ? 'true' : 'false');
        x.tabIndex = on ? 0 : -1;
      });
      seg.style.setProperty('--i', buttons.indexOf(b));
      if (focus) b.focus();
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

  /* ── wiring ── */

  var form = null;

  function mount() {
    var now = byId('engine-test-form');
    if (!now || now === form) return !!now;
    form = now;
    form.addEventListener('submit', startRun);
    byId('btn-engine-test').addEventListener('click', startRun);
    wireSeg(document.querySelector('[data-eng-seg="kind"]'));
    return true;
  }

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    shown = d.group === 'settings' && d.view === VIEW && mount();
    if (!shown) { stopPolling(); return; }
    loadHealth();
    if (runId) poll();
  });
  document.addEventListener('mm:you-hidden', function () {
    shown = false;
    stopPolling();
  });
  mount();
})();
