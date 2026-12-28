/**
 * Connect Claude in the Profile pane (templates/_profile_claude.html): the row under Connected apps,
 * and the view that counts down the ten minutes. Only a press starts them.
 *
 * Requires: core/api.js (MM.api), core/dom.js (MM.dom), core/reauth.js (MM.reauth),
 * ui-feedback.js (UIFeedback), watch/you.js (MM.you).
 */
(function () {
  'use strict';

  var ADDRESS = '/api/account/claude';
  var WORDS = 'Ask Claude to find and play things here';
  var UNREACHED = 'Couldn’t reach mediaman. Check your connection and try again.';
  var ASK_EVERY = 3; // seconds, while the view is on show
  var COPIED_MS = 1600;
  var SAY_MS = 300; // the view has to be on show before a screen reader hears it

  function start() {
    var root = document.querySelector('[data-you-group="profile"]');
    if (!root || !MM.dom.mount(root, 'claude')) return;
    var row = document.getElementById('account-row-claude');
    var box = document.getElementById('claude-window');
    if (!row || !box) return;

    function byId(id) { return document.getElementById(id); }
    var left = byId('claude-left');
    var head = byId('claude-head');
    var line = byId('claude-line');
    var steps = byId('claude-steps');
    var note = byId('claude-note');
    var stop = byId('claude-stop');
    var said = byId('claude-said');
    var address = byId('claude-address');
    var copy = byId('claude-copy');
    var parts = [box, steps, note, stop];

    var state = null; // the server's last answer
    var view = null; // the view of Profile on show
    var watching = false; // the view is counting the ten minutes down
    var pressed = false; // the view is being opened by the press that started them
    var offRow = null; // stands in the row's place where there is no web address
    var busy = false;
    var asked = 0; // only the newest answer is taken
    var timer = null;
    var seconds = 0;
    var saidFor = {}; // what has been said, by the window it was said of
    // A link to the row: the pane comes after the page, too late for the browser to scroll to it.
    var linked = window.location.hash === '#account-row-claude';

    function take(data) {
      state = {
        open: data.open,
        ends: data.ends_at ? Date.parse(data.ends_at) : 0,
        // The server's clock, so that a wrong one here counts right.
        skew: Date.parse(data.now) - Date.now(),
        address: data.address,
        connected: data.connected,
      };
    }

    function msLeft() {
      return state && state.ends ? Math.max(0, state.ends - Date.now() - state.skew) : 0;
    }

    function running() { return !!state && state.open && msLeft() > 0; }

    function say(words) {
      said.textContent = '';
      setTimeout(function () { said.textContent = words; }, SAY_MS);
    }

    function sayOnce(what, words) {
      var key = what + state.ends;
      if (saidFor[key]) return;
      saidFor[key] = true;
      say(words);
    }

    function makeOffRow() {
      var admin = row.hasAttribute('data-admin');
      var words = admin
        ? ['mediaman needs a web address first. ', MM.dom.el('a', 'yo-link', 'Set it in Settings, under Connections.', { href: '/?you=settings/connections' })]
        : ['Ask an admin to give mediaman its web address.'];
      return MM.dom.el('div', 'yo-row', [
        row.querySelector('.yo-row__ico').cloneNode(true),
        MM.dom.el('span', 'yo-row__label', [
          MM.dom.el('span', '', 'Connect Claude', { 'data-claude-name': '' }),
          MM.dom.el('span', 'yo-row__sub', MM.dom.el('span', 'yo-note', words)),
        ]),
      ], { 'data-claude-row': '' });
    }

    function drawRow() {
      if (!state) return;
      if (state.address === null) {
        if (!offRow) {
          offRow = makeOffRow();
          row.replaceWith(offRow);
        }
        return;
      }
      if (offRow) {
        offRow.replaceWith(row);
        offRow = null;
      }
      if (busy) return;
      var minutes = Math.ceil(msLeft() / 60000);
      row.querySelector('[data-claude-sub]').textContent = running()
        ? 'Open for ' + minutes + (minutes === 1 ? ' more minute' : ' more minutes')
        : WORDS;
    }

    function drawView() {
      // Whole seconds gone by, so it reads 9:59 from the start and the box beside it never re-wraps.
      var time = Math.floor(msLeft() / 1000);
      var over = msLeft() === 0;
      var had = over && steps.contains(document.activeElement);
      left.textContent = Math.floor(time / 60) + ':' + ('0' + (time % 60)).slice(-2);
      box.classList.toggle('is-over', over);
      head.textContent = over ? 'The ten minutes are over' : 'Ready for your Claude';
      line.textContent = over ? 'Nothing was connected.' : 'One connection, and only in this time.';
      address.textContent = state.address;
      parts.forEach(function (part) { part.hidden = false; });
      steps.hidden = note.hidden = over;
      if (!busy) stop.textContent = over ? 'Start again' : 'Stop';
      stop.classList.toggle('yo-wide-btn--add', over);
      if (had) stop.focus({ preventScroll: true });
      if (over) sayOnce('over', 'The ten minutes are over. Nothing was connected.');
      else if (time <= 60) sayOnce('minute', 'One minute left');
    }

    function hideView() {
      parts.forEach(function (part) { part.hidden = true; });
      said.textContent = '';
    }

    // Back to Profile, as the pane's own Back goes.
    function goBack() {
      watching = false;
      view = null;
      document.querySelector('[data-you-back]').click();
    }

    // Opened by its address with nothing running: Profile shows in its place.
    function turnAway() {
      watching = false;
      view = null;
      MM.you.go('profile', { replace: true });
    }

    function apply() {
      drawRow();
      if (view !== 'profile/claude') return;
      if (!watching) {
        if (!running()) { turnAway(); return; }
        watching = true;
      } else if (state.connected) {
        UIFeedback.toast('Claude is connected', { variant: 'success' });
        goBack();
        return;
      } else if (!state.ends) {
        // Stopped from somewhere else.
        goBack();
        return;
      }
      drawView();
    }

    function read() {
      var mine = (asked += 1);
      MM.api.get(ADDRESS).then(function (data) {
        if (mine !== asked) return;
        take(data);
        apply();
      }, function (err) {
        if (mine !== asked || view !== 'profile/claude' || watching) return;
        UIFeedback.error(MM.api.messageOf(err, UNREACHED));
        turnAway();
      });
    }
    var askAgain = MM.api.poll(read);

    function tick() {
      if (state) {
        drawRow();
        if (view === 'profile/claude' && watching) drawView();
      }
      seconds += 1;
      if (view === 'profile/claude' && !document.hidden && seconds % ASK_EVERY === 0) askAgain();
    }

    // The control takes no second press, and keeps its size.
    function wait(control, words) {
      busy = true;
      control.setAttribute('aria-disabled', 'true');
      var spinner = MM.dom.el('span', 'btn-spinner', null, { 'aria-hidden': 'true' });
      if (control === row) {
        row.querySelector('.yo-row__chev').setAttribute('hidden', '');
        row.querySelector('[data-claude-sub]').textContent = words;
        row.appendChild(spinner);
      } else {
        control.textContent = '';
        control.appendChild(spinner);
        control.appendChild(document.createTextNode(words));
      }
      return function () {
        busy = false;
        control.removeAttribute('aria-disabled');
        spinner.remove();
        if (control === row) {
          row.querySelector('.yo-row__chev').removeAttribute('hidden');
          drawRow();
        } else if (view === 'profile/claude' && watching) {
          drawView();
        }
      };
    }

    function begin(control) {
      var done = wait(control, 'Starting…');
      MM.reauth.run(function () { return MM.api.post(ADDRESS); }, { what: 'connect Claude' }).then(function (data) {
        asked += 1;
        take(data);
        done();
        if (view === 'profile/claude') {
          watching = true;
          drawView();
        } else if (view === 'profile') {
          pressed = true;
          MM.you.go('profile/claude');
        }
        say('Ten minutes left');
      }, function (err) {
        done();
        if (err && err.error === 'reauth_cancelled') return;
        if (err && err.error === 'no_address') { read(); return; }
        UIFeedback.error(MM.api.messageOf(err, UNREACHED));
      });
    }

    function end() {
      var done = wait(stop, 'Stopping…');
      MM.api.delete(ADDRESS).then(function (data) {
        asked += 1;
        take(data);
        watching = false;
        done();
        drawRow();
        // Claude may have connected since the page last asked.
        UIFeedback.toast(state.connected ? 'Claude is connected' : 'Stopped. Nothing was connected.', { variant: 'success' });
        if (view === 'profile/claude') goBack();
      }, function (err) {
        done();
        UIFeedback.error(MM.api.messageOf(err, UNREACHED));
      });
    }

    row.addEventListener('click', function () {
      if (busy) return;
      if (running()) {
        pressed = true;
        MM.you.go('profile/claude');
      } else {
        begin(row);
      }
    });

    stop.addEventListener('click', function () {
      if (busy) return;
      if (msLeft() === 0) begin(stop);
      else end();
    });

    copy.addEventListener('click', function () {
      MM.dom.copyText(address.textContent).then(function () {
        if (copy.textContent === 'Copied') return;
        copy.style.minWidth = copy.offsetWidth + 'px';
        copy.textContent = 'Copied';
        setTimeout(function () {
          copy.textContent = 'Copy';
          copy.style.minWidth = '';
        }, COPIED_MS);
      }, function () {
        UIFeedback.error('Couldn’t copy. Select the address and copy it.');
      });
    });

    document.addEventListener('mm:you-shown', function (e) {
      if (!e.detail || e.detail.group !== 'profile') return;
      // Mediaman answers again: the window is asked about anew, and the view on show stays.
      if (e.detail.again) {
        askAgain();
        return;
      }
      view = e.detail.view;
      if (!timer) timer = setInterval(tick, 1000);
      seconds = 0;
      if (view === 'profile/claude') {
        if (pressed) {
          watching = true;
          drawView();
        } else {
          watching = false;
          hideView();
          read();
        }
      } else {
        watching = false;
        if (view === 'profile') read();
      }
      if (view === 'profile' && linked) {
        linked = false;
        // Scrolled to and not focused: a key pressed by chance must not start the ten minutes.
        row.scrollIntoView({ block: 'center' });
      }
      pressed = false;
    });
    document.addEventListener('mm:you-hidden', function (e) {
      if (!e.detail || e.detail.group !== 'profile') return;
      view = null;
      watching = false;
      clearInterval(timer);
      timer = null;
    });
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && (view === 'profile' || view === 'profile/claude')) askAgain();
    });

    read();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
