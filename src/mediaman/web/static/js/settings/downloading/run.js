/**
 * settings/downloading/run.js — Try a real download, in the answer card: the title to try,
 * then the five steps as the server tells them.
 *
 * A run goes on by itself, so it is picked up again: from the page's read (data.run), or by
 * its id where it ended while the page was away. It is asked every 2 seconds, only while it
 * runs and the page is on show.
 *
 *   D.run.card()                the card's parts while there is a title to choose or a run to show
 *   D.run.open(data), .close()  Try a real download, and put its card away
 *   D.run.adopt(data)           take up a run the page's read names
 *   D.run.show(on, left)        the page is on show or not; `left` once Downloading is left
 *   D.run.changed               set by home: the card needs painting again
 *
 * Load after core.js and words.js.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  var API = '/api/engine/test-run';
  var POLL_MS = 2000;
  // The five steps in the server's order, by the mark of the way each one is on.
  var STATIONS = [0, 1, 1, 2, 2];
  var STATE = { pending: 'wait', running: 'busy', ok: 'ok', problem: 'bad' };
  var SAID = { ok: 'done', bad: 'failed', busy: 'working', wait: 'waiting' };

  var form = null; // {title, kind, why, starting}
  var run = null; // as the server last told it
  var known = null; // the id of the last run taken up, so a read of before cannot bring it back
  var lost = false;
  var shown = false;
  var timer = null;
  var asking = false;

  function changed() { if (api.changed) api.changed(); }

  function stop() {
    clearTimeout(timer);
    timer = null;
  }

  function later() {
    stop();
    if (!shown || !run || !run.running) return;
    timer = setTimeout(MM.api.poll ? MM.api.poll(ask) : ask, POLL_MS);
  }

  function ask() {
    stop();
    if (asking || !shown || !run || !run.running) return;
    var id = run.run_id;
    asking = true;
    MM.api.get(API + '/' + encodeURIComponent(id)).then(function (got) {
      asking = false;
      if (!run || run.run_id !== id) { later(); return; }
      run = got.run;
      changed();
      if (run.running) { later(); return; }
      // Its end changes what the page says: the last real download, and what stands in the way.
      D.reload();
    }, function (err) {
      asking = false;
      if (!run || run.run_id !== id) return;
      var status = err && err.status;
      // A blip must not end the watch on a run still going; a refusal will not change.
      if (!(status >= 400 && status < 500)) { later(); return; }
      run = null;
      lost = true;
      changed();
    });
  }

  function follow(next) {
    run = next;
    known = next.run_id;
    form = null;
    lost = false;
    later();
  }

  /* Called while the card is being painted, so it asks for no other painting. */
  function adopt(data) {
    var next = data && data.run;
    if (next && next.running && next.run_id !== known) follow(next);
  }

  function open(data) {
    var suggest = (data && data.suggest) || {};
    var had = run || form || {};
    var keep = had.title && had.code !== 'nothing_small';
    form = {
      title: keep ? had.title : suggest.title || '',
      kind: (keep ? had.kind : suggest.kind) === 'movie' ? 'movie' : 'tv',
      why: '',
      starting: false
    };
    run = null;
    lost = false;
    stop();
    changed();
  }

  function close() {
    form = null;
    run = null;
    lost = false;
    stop();
    changed();
  }

  function show(on, left) {
    shown = on;
    if (on) { if (run && run.running) ask(); return; }
    stop();
    // A result that has been seen is old news on the next visit.
    if (left && run && !run.running) run = null;
    if (left) lost = false;
  }

  function start() {
    var title = form.title.trim();
    var mine = form;
    if (mine.starting) return;
    if (!title) { refuse('Type a title.'); return; }
    mine.starting = true;
    mine.why = '';
    changed();
    MM.api.post(API, { title: title, kind: mine.kind }).then(function (got) {
      follow(got.run);
      changed();
    }, function (err) {
      if (form !== mine) return;
      mine.starting = false;
      var data = (err && err.data) || {};
      // One is going already: that one is shown.
      if (err && err.status === 409 && data.run) { follow(data.run); changed(); return; }
      if (err && err.status === 422 && data.error !== 'not_ready') {
        refuse('Type a title of at most 200 letters, on one line.');
        return;
      }
      refuse(MM.api.messageOf(err, 'mediaman didn’t answer. Try again.'));
    });
  }

  function refuse(why) {
    form.why = why;
    changed();
  }

  /* ── The card of the title to try ── */

  function formBody(el, fresh) {
    if (fresh) {
      el.innerHTML = '<form class="dlg-try" novalidate><div class="dlg-try__row">' +
        '<div class="fld"><label class="fld-lbl" for="dlg-try-title">Title</label>' +
        '<input class="inp" id="dlg-try-title" type="text" maxlength="200" autocomplete="off" spellcheck="false" aria-describedby="dlg-try-help"></div>' +
        D.seg('kind', [['tv', 'Episode'], ['movie', 'Film']], form.kind, 'Kind') +
        '</div><p class="fld-sub" id="dlg-try-help"></p>' +
        '<div class="dlg-acts"><button type="submit" class="btn btn--primary"></button>' +
        '<button type="button" class="btn btn--ghost" data-act="test-close">Cancel</button></div></form>';
      var box = el.querySelector('form');
      var input = el.querySelector('.inp');
      input.value = form.title;
      box.addEventListener('submit', function (e) { e.preventDefault(); if (form) start(); });
      box.addEventListener('input', function () {
        form.title = input.value;
        if (form.why) { form.why = ''; formBody(el); }
      });
      D.wireSeg(el.querySelector('.aio-seg'), function (kind) { form.kind = kind; });
      box.addEventListener('keydown', function (e) {
        // Escape puts this card away, not the whole pane.
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      });
    }
    var help = el.querySelector('.fld-sub');
    var field = el.querySelector('.inp');
    var button = el.querySelector('.btn--primary');
    help.textContent = form.why || 'A short episode is best. It takes a few minutes, 30 at the most, and can’t be stopped halfway.';
    help.classList.toggle('is-err', !!form.why);
    if (form.why) { help.setAttribute('role', 'alert'); field.setAttribute('aria-invalid', 'true'); field.focus(); }
    else { help.removeAttribute('role'); field.removeAttribute('aria-invalid'); }
    button.setAttribute('aria-disabled', String(form.starting));
    button.innerHTML = form.starting ? '<span class="btn-spinner" aria-hidden="true"></span>Starting…' : 'Start';
  }

  /* ── The card of a run ── */

  function foundText(found, name) {
    var size = found.size_bytes ? ' · ' + Math.round(found.size_bytes / 1048576) + ' MB' : '';
    return name + size + (found.indexer ? ', from ' + found.indexer : '');
  }

  function make(tag, cls) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    return el;
  }

  function newStep() {
    var li = make('li', 'dlg-step');
    var mark = make('span', 'dlg-step__m');
    var words = make('span', 'dlg-step__t');
    mark.setAttribute('aria-hidden', 'true');
    [make('span', 'dlg-step__n'), make('span', 'sr-only'), make('small', '')].forEach(function (kid) { words.appendChild(kid); });
    li.appendChild(mark);
    li.appendChild(words);
    return li;
  }

  /* The steps are kept and changed in place, so a spinner does not start over at each answer. */
  function stepsBody(el, fresh) {
    var list = fresh ? null : el.querySelector('.dlg-steps');
    if (!list) {
      el.innerHTML = '';
      list = make('ol', 'dlg-steps');
      run.steps.forEach(function () { list.appendChild(newStep()); });
      el.appendChild(list);
    }
    Array.prototype.forEach.call(list.querySelectorAll('.dlg-step'), function (li, i) {
      var step = run.steps[i];
      var state = STATE[step.state] || 'wait';
      var words = li.querySelector('.dlg-step__t');
      if (li.getAttribute('data-state') !== state) {
        li.setAttribute('data-state', state);
        li.className = 'dlg-step is-' + state;
        if (state === 'busy') li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
        li.querySelector('.dlg-step__m').innerHTML = state === 'ok' ? D.ico('i-check') : state === 'bad' ? D.ico('i-xmark')
          : state === 'busy' ? '<span class="btn-spinner"></span>' : '';
      }
      li.querySelector('.dlg-step__n').textContent = step.name;
      li.querySelector('.sr-only').textContent = ', ' + SAID[state];
      var small = words.querySelector('small');
      var text = i === 0 && state === 'ok' && run.found ? foundText(run.found, W.runName(run)) : step.text || '';
      small.textContent = text;
      small.hidden = !text;
      var bar = words.querySelector('progress');
      var sized = i === 2 && state === 'busy' && typeof run.done === 'number';
      if (sized && !bar) {
        bar = make('progress', 'watch-bar dlg-bar');
        bar.setAttribute('max', '100');
        bar.setAttribute('aria-label', 'Downloaded');
        words.appendChild(bar);
      }
      if (sized) bar.setAttribute('value', String(Math.round(run.done * 100)));
      else if (bar) bar.remove();
    });
  }

  function marks() {
    var states = run.steps.map(function (s) { return s.state; });
    var bad = states.indexOf('problem');
    var busy = run.running ? Math.max(0, states.indexOf('running') < 0 ? states.indexOf('pending') : states.indexOf('running')) : -1;
    var on = run.running ? STATIONS[busy] : bad < 0 ? 3 : STATIONS[bad];
    return [0, 1, 2].map(function (station) {
      if (station < on) return 'ok';
      if (station > on) return 'wait';
      return run.running ? 'busy' : on === 0 ? 'care' : 'bad';
    });
  }

  function headHtml(words) {
    var esc = D.esc;
    function p(text) { return text ? '<p>' + esc(text) + '</p>' : ''; }
    return (words.lead ? '<span class="dlg-lead is-' + words.tone + '">' + words.lead + '</span>' : '') +
      '<h3 class="dlg-now__t" tabindex="-1">' + esc(words.title) + '</h3>' + p(words.text) + p(words.more);
  }

  function endActs(words) {
    if (words.done) return [['test-close', 'Done', 'primary']];
    var acts = words.choose ? [['test', 'Choose another title', 'primary']]
      : words.open ? [['visit', 'Open NZBGet', 'primary'], ['test', 'Try again', 'secondary']]
        : [['test', 'Try again', 'primary']];
    return acts.concat([['test-close', 'Close', 'ghost']]);
  }

  function card() {
    if (form) {
      return {
        key: 'test-form',
        head: headHtml({ title: 'Try a real download',
          text: 'Fetches a small file, three at the most, files it in a test folder and clears it away. Your library isn’t touched.' }),
        acts: [],
        more: formBody
      };
    }
    if (lost) {
      return {
        key: 'test-lost',
        head: headHtml({ tone: 'care', lead: 'It can’t be followed', title: 'mediaman lost track of the test',
          text: 'It restarted, or you were signed out. Run it again.' }),
        acts: [['test', 'Try again', 'primary'], ['test-close', 'Close', 'ghost']]
      };
    }
    if (!run) return null;
    var words = W.run(run);
    return {
      key: 'test-' + run.run_id + (run.running ? '' : '-end'),
      head: headHtml(words),
      acts: run.running ? [] : endActs(words),
      marks: marks(),
      more: stepsBody
    };
  }

  var api = D.run = { card: card, open: open, close: close, adopt: adopt, show: show, changed: null };
})();
