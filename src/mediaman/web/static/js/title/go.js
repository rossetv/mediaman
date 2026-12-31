/* The one button of a title's page, which turns from Get into Play where it stands, and the
 * line under it. MM.title.go.make(page) answers {button, cancel, more, under, draw()}: the four
 * nodes for the page to place, and draw() to bring them up to what page.data() and page.now() say.
 * *cancel* stops what is on its way, and *more* is a held film's "..." button.
 * MM.title.go.again(page, again) sends the {url, body} that gets a title, or a season, again, and
 * rejects with {text, final} where that is turned down.
 * MM.title.go.cancelled(name, came, again) says what a cancel that was answered came to: *came* is
 * {arrived, all}, how much had arrived and whether that is everything, and *again* asks once more for
 * just what was cancelled. MM.title.go.since(ref, was) tells *came* from the `now` it was pressed on.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var T = window.MM.title = window.MM.title || {};

  var LOOKS = { play: 'watch-btn--play', get: 'btn--primary', off: 'btn--primary', way: 'watch-btn--grey' };
  var DOWNLOADS = '/?you=downloads';

  /* What came between the two: how many episodes, or the film, and whether that is all of it. */
  function arrived(was, now) {
    if (!was.seasons.length) {
      var there = !!(now.library_ref && !was.library_ref) || !!(now.item && now.item.state === 'almost_ready');
      return { arrived: there ? 1 : 0, all: there };
    }
    var had = {};
    was.seasons.forEach(function (s) { had[s.number] = s; });
    var out = { arrived: 0, all: true };
    (now.seasons || []).forEach(function (s) {
      var before = had[s.number] || {};
      out.arrived += Math.max(0, (s.have || 0) - (before.have || 0));
      if (before.part && (s.have || 0) < (s.all || s.out || 0)) out.all = false;
    });
    out.all = out.all && out.arrived > 0;
    return out;
  }

  /* What of the title *ref* came since *was* was read; nothing where that cannot be told. */
  function since(ref, was) {
    return window.MM.api.get('/api/watch/title/' + encodeURIComponent(ref) + '/now').then(function (now) { return arrived(was, now); },
      function () { return { arrived: 0, all: false }; });
  }

  function cancelled(name, came, again) {
    window.UIFeedback.toast(name + (came.all ? ' is already here' : came.arrived ? ': ' + came.arrived + ' arrived, the rest is cancelled' : ' is cancelled'),
      came.all || !again ? {} : { action: { label: 'Undo', onClick: again } });
  }

  function getAgain(page, again) {
    var MM = window.MM;
    var core = window.MMWatch.core;
    return MM.api.post(core.safePath(again.url), again.body).then(function (got) {
      if (got.back || got.joined) core.toast(got.message, { variant: 'info' });
      // A read that fails is not the press turned down.
      return Promise.resolve(page.refresh()).catch(function () {});
    }, function (err) {
      // What it was pressed on may be back or gone since.
      page.refresh();
      throw { text: core.viewerRefusal(err) || MM.api.messageOf(err, 'Couldn’t get it again. Try again.'), final: (err.data || {}).retry === false };
    });
  }

  function make(page) {
    var dom = window.MM.dom;
    var el = dom.el;
    var safePath = window.MMWatch.core.safePath;

    var button = el('a', 'btn btn--lg ttl-go', null, { 'data-ttl-act': 'primary' });
    var fill = button.appendChild(el('span', 'ttl-go__fill', null, { 'aria-hidden': 'true' }));
    var face = null;
    var label = null;
    var faceOf = '';
    var more = el('button', 'btn watch-btn--grey ttl-round', dom.icon('i-ellipsis'), { type: 'button', 'aria-haspopup': 'dialog' });
    var cancel = el('button', 'btn btn--lg watch-btn--grey ttl-cancel', 'Cancel', { type: 'button', 'data-ttl-act': 'cancel' });
    var under = el('div', 'ttl__under ttl-under');

    var stand = null;
    var film = null; // the held film's {key, title, ...} for more.js, made once
    var langs = null;
    var size; // what a film would take, asked for once
    var pending = false;
    var cancelling = null; // the `now` that Cancel was pressed on, till the title is read anew
    var refused = null; // {text, final, seasons, mode} of a press the server turned down
    var drawn = {};
    var spoken = el('p', 'sr-only', null, { role: 'status' }); // what the button turned into, where no line says it

    function ask(seasons, from, again) {
      if (pending) return;
      pending = true;
      refused = null;
      var mode = stand.mode;
      draw();
      (again ? getAgain(page, again) : page.ask(seasons, from)).then(function () {
        pending = false;
        draw();
      }, function (why) {
        pending = false;
        refused = { text: why.text, final: why.final, seasons: seasons, again: again, mode: mode };
        draw();
      });
    }

    function press() {
      if (stand.mode === 'get') ask(stand.seasons, 'main', stand.again);
    }
    button.addEventListener('click', press);
    // Without an href the browser presses it for neither key.
    button.addEventListener('keydown', function (e) {
      if (button.hasAttribute('href') || (e.key !== 'Enter' && e.key !== ' ')) return;
      e.preventDefault();
      press();
    });
    /* Asks once more for *bodies*, what a cancel says it stopped, a season at a time; of a film, or
     * of a viewer's request, as any press on Get does, which has its mail come again. */
    function again(ref, coming, bodies) {
      var asked = !bodies || !coming.length ? page.ask(coming.length ? coming : null, 'main')
        : bodies.reduce(function (before, body) {
          return before.then(function () { return window.MM.api.post('/api/watch/manage/' + encodeURIComponent(ref) + '/wanted', Object.assign({ wanted: true }, body)); });
        }, Promise.resolve()).then(page.refresh);
      asked.catch(function (why) { window.UIFeedback.error(why.text || window.MM.api.messageOf(why, 'Couldn’t ask for it again.')); });
    }

    /* Sent at the press: what comes while it is thought over would have to be thrown away. */
    function stop() {
      var now = page.now();
      var item = now.item;
      if (cancelling || !item) return;
      var ref = page.ref();
      var admin = item.can.indexOf('stop') !== -1;
      var body = {};
      if (item.kind === 'show') {
        if (admin) body.seasons = typeof item.season === 'number' ? [item.season] : (item.seasons || []).map(function (s) { return s.n; });
        body.episodes = now.seasons.reduce(function (all, s) {
          return all.concat((s.coming || []).map(function (e) { return [s.number, e.n]; }));
        }, []);
      }
      cancelling = now;
      draw();
      window.MM.api.post('/api/downloads/' + encodeURIComponent(item.key) + (admin ? '/stop' : '/forget'), body).then(function (answer) {
        var coming = now.seasons.filter(function (s) { return s.part; }).map(function (s) { return s.number; });
        page.refresh();
        var bodies = answer.again || [];
        // A viewer's names the seasons a new request is to ask for.
        var asked = admin ? coming : (bodies[0] || {}).search_seasons || [];
        cancelled(item.title, answer, bodies.length ? function () { again(ref, asked, admin ? bodies : null); } : null);
      }, function (err) {
        cancelling = null;
        window.UIFeedback.error(window.MM.api.messageOf(err, 'Couldn’t cancel it. Try again.'));
        page.refresh();
        draw();
      });
    }
    cancel.addEventListener('click', stop);
    more.addEventListener('click', function () { window.MM.title.more.open(film, more); });

    function attr(node, name, value) {
      if (value === null || value === false) node.removeAttribute(name);
      else if (node.getAttribute(name) !== String(value)) node.setAttribute(name, value);
    }

    function drawButton() {
      var mode = stand.mode;
      var press = mode === 'get' || mode === 'off';
      var downloads = stand.listed && mode === 'way';
      var busy = pending && mode === 'get';
      attr(button, 'hidden', mode === 'none' ? '' : null);
      if (mode === 'none') return;
      var fresh = mode === 'play' && !!drawn.mode && drawn.mode !== 'play';
      var was = button.classList.contains('is-fresh');
      button.className = 'btn btn--lg ttl-go is-' + mode + ' ' + LOOKS[mode] + (fresh || (was && mode === 'play') ? ' is-fresh' : '');
      if (mode !== drawn.mode) dom.placed(button);
      drawn.mode = mode;
      attr(button, 'href', mode === 'play' ? safePath(stand.href) || '#' : downloads ? DOWNLOADS : null);
      attr(button, 'data-dl-open', downloads ? '' : null);
      attr(button, 'role', press ? 'button' : null);
      attr(button, 'tabindex', press ? '0' : null);
      attr(button, 'aria-disabled', mode === 'off' ? 'true' : null);
      attr(button, 'aria-busy', busy ? 'true' : null);
      attr(button, 'aria-label', downloads ? stand.text + '. See it in Downloads' : null);
      fill.style.transform = 'scaleX(' + (stand.pct > 0 ? Math.min(stand.pct, 100) / 100 : 0) + ')';
      // A percent counts up in place; any other change of words comes in anew.
      var key = [mode, busy, stand.pct === null ? stand.text : ''].join('|');
      if (key !== faceOf) {
        faceOf = key;
        if (face) face.remove();
        face = button.appendChild(el('span', 'ttl-go__face'));
        if (busy) face.appendChild(el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }));
        else if (stand.icon) face.appendChild(dom.icon(stand.icon, stand.live ? 'is-live' : ''));
        label = face.appendChild(el('span', 'ttl-go__text'));
      }
      dom.setText(label, stand.text);
    }

    /* On what is on its way, for whoever may stop it. Of a show that plays, each season has its own. */
    function drawCancel(now) {
      var can = now.item && stand.mode === 'way' && now.item.can.some(function (c) { return c === 'stop' || c === 'forget'; });
      var busy = !!cancelling && cancelling === now;
      if (!busy) cancelling = null;
      attr(cancel, 'hidden', can ? null : '');
      attr(cancel, 'aria-disabled', busy ? 'true' : null);
      dom.setText(cancel, busy ? 'Cancelling…' : 'Cancel');
    }

    /* The held film *d* as more.js takes it, or null. */
    function heldFilm(d) {
      // One that can't be played just now is held all the same.
      if (d.kind !== 'movie' || (stand.mode !== 'play' && !stand.away) || !d.library_ref) return null;
      var key = d.library_ref.replace(/^movie-/, '');
      if (!film || film.key !== key) {
        film = { key: key, title: d.title, episode: null, art: d.backdrop_url };
        langs = window.MM.title.more.line(film);
      }
      return film;
    }

    /* The part of the line under the button named *name*, made again only where *says*
     * differs, so that nothing is read out twice. */
    function part(name, says, build) {
      var had = drawn[name];
      var key = says ? JSON.stringify(says) : '';
      if (had && had.key === key) return had.node;
      var node = key ? build(says) : null;
      drawn[name] = { key: key, node: node };
      return node;
    }

    function linkOf(link) {
      var href = { downloads: DOWNLOADS, settings: '/?you=downloads', mail: window.MMWatch.core.settingsUrl }[link.act];
      if (href) {
        return el('a', 'ttl-link', link.text, { href: href, 'data-dl-open': link.act === 'downloads' ? '' : null });
      }
      var b = el('button', 'ttl-link', link.text, { type: 'button' });
      // One made again as its line's words change is no news under the finger.
      var had = under.querySelector('.ttl-link');
      if (!had || had.textContent !== link.text) dom.placed(b);
      b.addEventListener('click', function () {
        if (link.act === 'get') ask(link.seasons, 'main');
        else page.refresh();
      });
      return b;
    }

    function progressOf(play) {
      var bar = el('progress', 'watch-bar watch-bar--banner', null, { max: 100, value: play.pct, 'aria-hidden': 'true' });
      return el('div', 'ttl__progress', [bar, play.left ? el('span', '', dom.minutes(play.left) + ' left') : null]);
    }

    function lineOf(l) {
      var words = el('span', '', [l.text, l.text && l.link ? ' ' : null, l.link ? linkOf(l.link) : null]);
      return el('p', 'ttl__status', words, { role: 'status' });
    }

    function errorOf(why) {
      var again = null;
      if (!why.final) {
        again = el('button', 'ttl__retry', 'Try again', { type: 'button', 'data-ttl-act': 'retry' });
        dom.placed(again);
        again.addEventListener('click', function () { ask(why.seasons, 'main', why.again); });
      }
      return el('p', 'ttl__error', [dom.icon('i-circle-exclamation'), el('span', '', why.text), again], { role: 'alert' });
    }

    function drawUnder(d, now) {
      var play = stand.mode === 'play' && d.play && d.play.progress_pct
        ? { pct: d.play.progress_pct, left: d.play.minutes_left } : null;
      var line = refused ? null : window.MM.title.words.line(d, now, page.admin, size);
      var nodes = [
        part('progress', play, progressOf),
        part('line', line, lineOf),
        part('error', refused, errorOf),
        // Its languages are read from the file.
        heldFilm(d) && !stand.away ? langs : null
      ].filter(Boolean);
      // Only what differs is moved, so that the focus and a screen reader stay where they are.
      Array.prototype.slice.call(under.childNodes).forEach(function (n) {
        if (nodes.indexOf(n) < 0) n.remove();
      });
      nodes.forEach(function (n, i) {
        if (under.childNodes[i] !== n) under.insertBefore(n, under.childNodes[i] || null);
      });
      // Its room is kept, so that nothing below jumps under a finger: of a show that plays, a season asked
      // for has a line of its own.
      attr(under, 'hidden', d.kind === 'movie' && stand.mode === 'play' && !nodes.length ? '' : null);
    }

    /* A press on Get, and the title landing, are said even where the line stays as it was. */
    function speak(was, lineWas) {
      var line = (drawn.line || {}).key;
      if (button.parentNode && spoken.parentNode !== button.parentNode) button.parentNode.appendChild(spoken);
      if (was && was !== stand.mode && (!line || line === lineWas)) {
        spoken.textContent = stand.mode === 'play' ? 'Ready to play' : stand.mode === 'none' ? '' : stand.text;
      }
    }

    /* What a film would take, which only an admin is told before asking. */
    function askSize(d) {
      if (size !== undefined || !page.admin || d.kind !== 'movie' || stand.mode !== 'get') return;
      size = null;
      window.MM.api.get('/api/watch/admin/title/' + encodeURIComponent(d.ref) + '/size').then(function (found) {
        size = found;
        draw();
      }, function () {});
    }

    function draw() {
      var d = page.data();
      var now = page.now();
      stand = window.MM.title.words.stand(d, now, page.admin);
      var pressedUnder = under.contains(document.activeElement);
      var pressed = document.activeElement === button;
      var stopped = document.activeElement === cancel;
      var was = drawn.mode;
      var lineWas = (drawn.line || {}).key;
      // Said until the title stands otherwise than when it was pressed.
      if (refused && refused.mode !== stand.mode) refused = null;
      drawButton();
      drawCancel(now);
      var held = heldFilm(d);
      attr(more, 'hidden', held ? null : '');
      if (held) attr(more, 'aria-label', 'More for ' + d.title);
      askSize(d);
      drawUnder(d, now);
      speak(was, lineWas);
      // What was pressed under the button went with its words.
      if (stopped && cancel.hasAttribute('hidden')) button.focus({ preventScroll: true });
      if (pressedUnder && !under.contains(document.activeElement)) button.focus({ preventScroll: true });
      // Gone itself, it leaves the focus on the line that says why.
      if (pressed && stand.mode === 'none') {
        under.setAttribute('tabindex', '-1');
        under.focus({ preventScroll: true });
      }
    }

    return { button: button, cancel: cancel, more: more, under: under, draw: draw };
  }

  T.go = { make: make, again: getAgain, cancelled: cancelled, since: since };
})();
