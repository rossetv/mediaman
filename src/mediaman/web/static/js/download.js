/**
 * download.js — behaviour for the per-token download confirm page: one button from Get it to
 * Play, the sentence under it and, of a show, its episodes.
 *
 * Reads server-supplied values from the #page-bootstrap JSON island (token, poll_token,
 * service, tmdb_id, download_state, watch_href, notify_by_email), presses Get it and follows the
 * download by polling. The words are downloads/say.js's. Lives in its own file, not an inline
 * <script>, so the CSP can forbid inline script.
 */
(function () {
  'use strict';

  var bootstrapEl = document.getElementById('page-bootstrap');
  if (!bootstrapEl) return;
  var raw = bootstrapEl.textContent;
  if (raw.toLowerCase().indexOf('</script') !== -1) {
    throw new Error('page-bootstrap: </script breakout detected — server-side escaping regression');
  }
  var boot = JSON.parse(raw);

  var D = window.MM.downloads;
  var el = window.MM.dom.el;
  var icon = window.MM.dom.icon;

  var _token = boot.token || '';
  var _pollToken = boot.poll_token || '';
  var _service = boot.service || '';
  var _tmdbId = boot.tmdb_id || 0;
  var _downloadState = boot.download_state || '';
  var _watchHref = boot.watch_href || '/';
  var _notifyByEmail = boot.notify_by_email === true;
  var _already = false;
  var _keptOut = ''; // the seasons that stayed out of a whole show, and why
  var _pollInterval = null;
  var _pollStopped = false;
  var _pollsSent = 0;
  var _pollDrawn = 0;
  var _polling = false;
  var _lastData = null;
  var _lastAt = 0;
  var _lineKey = '';
  var _episodesKey = '';

  /* Set once a 401 has reloaded the page, so a second one shows the notice instead of looping. */
  var RELOADED_KEY = 'mm-download-reloaded';
  var CLOSE = 'You can close this page. It carries on by itself.';
  var MAIL = 'We will send you a mail when it is ready to watch.';
  var SEARCHED = { searching: true, stuck: true, given_up: true };

  var page = document.querySelector('.share-page');
  var info = document.querySelector('.share-info');
  var act = document.getElementById('download-action');
  var flow = act.querySelector('[data-flow]');
  var line = act.querySelector('[data-say]');
  var episodes = act.querySelector('[data-eps]');
  var said = document.querySelector('[data-said]');

  function announce(words) { window.MM.dom.setText(said, words); }

  function colour(share) {
    page.style.setProperty('--sat', share);
    page.style.setProperty('--lum', 0.78 + 0.22 * share);
  }

  /* The words stand at the picture's foot, so what is added under the button would jerk them
     up: they glide. */
  function glide(change) {
    var from = info.getBoundingClientRect().top;
    change();
    var by = from - info.getBoundingClientRect().top;
    if (!by || !info.animate || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)) return;
    info.animate([{ transform: 'translateY(' + by + 'px)' }, { transform: 'none' }], { duration: 250, easing: 'cubic-bezier(.2,.8,.2,1)' });
  }

  /* The one button, or what stands in its place: another element only where what it does is
     another, and then it keeps the focus. */
  function element(tag) {
    var node = flow.firstElementChild;
    if (node && node.tagName === tag.toUpperCase()) return node;
    var focused = flow.contains(document.activeElement);
    var made = el(tag, 'share-pill');
    // A link with no address takes no focus; where it leads is set over this.
    if (tag === 'a') made.setAttribute('href', '');
    if (tag === 'div') {
      made.setAttribute('tabindex', '-1');
      made.appendChild(el('span', 'share-pill__fill'));
    }
    if (tag === 'button') made.setAttribute('type', 'button');
    made.appendChild(el('span', 'share-pill__in'));
    flow.textContent = '';
    flow.appendChild(made);
    if (focused) made.focus({ preventScroll: true });
    return made;
  }

  function pill(tag, kind, words, sign, live) {
    var node = element(tag);
    var was = node.getAttribute('data-kind');
    node.className = 'share-pill is-' + kind + (live ? ' is-live' : '');
    node.setAttribute('data-kind', kind);
    ['aria-disabled', 'aria-describedby', 'data-dl'].forEach(function (name) { node.removeAttribute(name); });
    var inside = node.querySelector('.share-pill__in');
    var icons = inside.querySelector('.ico') || inside.querySelector('.btn-spinner');
    if (inside.textContent !== words || !!icons !== !!sign) {
      inside.textContent = '';
      if (sign) inside.appendChild(sign);
      inside.appendChild(document.createTextNode(words));
    }
    // What it has become comes in; a figure that moves on does not.
    if (was !== kind) node.classList.add('is-new');
    return node;
  }

  function playPill() {
    pill('a', 'ready', 'Play', icon('i-play')).setAttribute('href', _watchHref);
  }

  function getPill(words, sign) {
    var button = pill('button', 'get', words, sign);
    button.setAttribute('data-dl', '');
    return button;
  }

  function progressPill(told) {
    var node = pill('div', told.state, told.text, null, told.live);
    node.querySelector('.share-pill__fill').style.transform = 'scaleX(' + (told.pct || 0) / 100 + ')';
  }

  function noPill() { flow.textContent = ''; }

  /* The sentence under the button: *lead* in bold, the words, then what *more* adds. */
  function sentence(lead, words, more) {
    var key = JSON.stringify([lead, words, !!more]);
    if (key === _lineKey) return;
    _lineKey = key;
    line.textContent = '';
    line.className = 'share-say';
    line.removeAttribute('role');
    line.removeAttribute('tabindex');
    if (lead) line.appendChild(el('b', '', lead + ' '));
    if (words) line.appendChild(document.createTextNode(words));
    if (more) more(line);
  }

  /* A status as downloads/say.js takes a title. */
  function titleOf(data) {
    return {
      kind: data.kind === 'show' || (!data.kind && _service === 'sonarr') ? 'show' : 'film',
      state: data.space ? 'waiting_for_space' : data.state, making: data.space === 'making_room', percent: data.progress, season: data.season,
      episode: data.episode, ready: data.ready, of: data.of, episodes: data.episodes || [],
      // Of several downloads the time is until all are in: when the next one lands is not told.
      coming: data.coming, left: data.minutes_left, minutes: data.coming === undefined ? data.minutes_left : null,
      day: data.day, arriving: data.arriving, setup: data.setup, stuck: data.stuck, told: data.told, sought: data.sought, next_look: data.next_look, asks: data.asks, can: [],
      looking: (data.state === 'searching' || data.state === 'stuck') && data.looking !== false,
      wait: data.wait
    };
  }

  function isThere(title) { return title.state === 'ready' && !title.arriving; }

  /* *part*: the button plays, and not all of the show is here. */
  function wordsOf(title, note, part) {
    if (isThere(title)) return note ? note + '.' : 'It’s here.';
    if (title.setup && SEARCHED[title.state]) return title.setup;
    var words;
    if (title.state === 'needs_attention') words = D.say(title, null).sub + ' ' + D.facts(title, null);
    else if (title.state === 'paused') words = 'It’s paused for now.';
    else if ((SEARCHED[title.state] && !title.looking) || title.state === 'coming' || title.state === 'almost_ready' || title.state === 'waiting_for_space') words = D.facts(title, null);
    else words = part || D.episodes(title) ? '' : CLOSE;
    if (part) return ['Some episodes can be watched now.', words || 'The rest follow.', _keptOut].filter(Boolean).join(' ');
    return [words, _notifyByEmail ? MAIL : '', _keptOut].filter(Boolean).join(' ');
  }

  /* The numbers are not buttons: the link's holder may not be signed in. */
  function drawEpisodes(title) {
    var found = D.episodes(title);
    var key = found ? JSON.stringify([found, title.percent]) : '';
    if (key === _episodesKey) return;
    _episodesKey = key;
    episodes.textContent = '';
    if (!found) return;
    var SAID = { ready: 'ready', moving: 'downloading', waits: 'waiting' };
    if (found.list.length) {
      var list = el('div', 'share-eps__list', found.list.map(function (e) {
        var node = el('span', 'share-ep is-' + e.state, [
          el('span', 'sr-only', e.name + ', ' + SAID[e.state]),
          el('span', '', String(e.n), { 'aria-hidden': 'true' })
        ], { title: e.name });
        if (e.state === 'moving' && typeof title.percent === 'number' && title.coming === undefined) node.style.setProperty('--done', Math.round(title.percent / 4) * 4 + '%');
        return node;
      }), { role: 'group', 'aria-label': 'Episodes' });
      episodes.appendChild(list);
    }
    if (found.note) episodes.appendChild(el('p', 'share-say', found.note));
  }

  /* It is here and nobody can play it: said as its title's page says it. */
  function heldBack(said) {
    glide(function () {
      progressPill({ state: 'queued', text: said.badge, pct: 0, live: false });
      sentence('', said.note);
      _episodesKey = '';
      episodes.textContent = '';
    });
    colour(0.25);
    announce(said.badge + '. ' + said.note);
  }

  function draw(data) {
    if (data.unplayable) { heldBack(data.unplayable); return; }
    var title = titleOf(data);
    var told = D.pill(title, null);
    glide(function () {
      if (told.state === 'ready') playPill();
      else progressPill(told);
      var part = told.state === 'ready' && !isThere(title);
      sentence(_already && !isThere(title) ? 'This was already on its way.' : '', wordsOf(title, data.ready_note, part));
      drawEpisodes(title);
    });
    var done = data.progress || 0;
    colour(title.state === 'downloading' ? 0.25 + 0.0065 * done : isThere(title) ? 1 : title.state === 'almost_ready' ? 0.92 : 0.25);
    announce(isThere(title) ? 'Ready to watch' : title.state === 'downloading' ? 'Downloading' : told.text);
  }

  function press(button) {
    /* Not the disabled attribute: that would drop the keyboard's focus. */
    if (button.getAttribute('aria-disabled') === 'true') return;
    var spin = el('span', 'btn-spinner', null, { 'aria-hidden': 'true' });
    getPill('Asking…', spin).setAttribute('aria-disabled', 'true');
    sentence('', '');
    /* Safari gives a clicked button no focus, and what comes next goes by where it is. Without
       scrolling: the picture's box would move under the words. */
    button.focus({ preventScroll: true });

    window.MM.api.post('/download/' + _token).then(function (data) {
      if (data.setup) { noted(data.setup); return; }
      _service = data.service;
      _tmdbId = data.tmdb_id;
      follow(data.poll_token, false, _notifyByEmail, data.kept_out);
    }, showRefusal);
  }

  function follow(pollToken, already, notify, keptOut, unplayable) {
    if (pollToken) {
      _pollToken = pollToken;
      /* A fresh token means polling can authenticate again. */
      _pollStopped = false;
    }
    _already = already;
    _notifyByEmail = notify;
    _keptOut = keptOut || '';
    draw({ state: 'searching', unplayable: unplayable });

    /* A 401 already stopped polling and told the visitor to reload. */
    if (!_pollStopped) {
      pollStatus();
      _startPolling();
    }
  }

  /* Asked for, but nothing is searched for until setup is done. */
  function noted(setup) {
    var told = D.pill({ kind: 'film', state: 'searching', setup: setup, can: [] }, null);
    glide(function () {
      progressPill(told);
      sentence('Asked for.', setup);
    });
    announce('Asked for. ' + setup);
  }

  /* Polling uses setInterval internally; _startPolling / _stopPolling manage the
     timer and the visibilitychange pause so the tab doesn't hammer the
     server while hidden. */
  function _startPolling() {
    if (!_pollToken) return;
    if (_pollInterval !== null) { clearInterval(_pollInterval); }
    _pollInterval = setInterval(window.MM.api.poll(pollStatus), 4000);
  }

  function _stopPolling() {
    if (_pollInterval !== null) { clearInterval(_pollInterval); _pollInterval = null; }
  }

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) {
      _stopPolling();
    } else if (_pollInterval === null && _downloadState !== 'ready' && !_pollStopped) {
      /* Resume: run one tick immediately then restart the interval. */
      pollStatus();
      _startPolling();
    }
  });

  function pollStatus() {
    /* Without a poll token the request can only be refused. */
    if (!_service || !_tmdbId || !_pollToken || _polling) return;
    _polling = true;
    /* Use the short-lived poll_token, not the long-lived download token. */
    var url = '/api/download/status?service=' + _service + '&tmdb_id=' + _tmdbId
      + '&poll_token=' + encodeURIComponent(_pollToken);
    var poll = ++_pollsSent;
    /* One that a newer answer has overtaken, or that comes once the title is ready. */
    function late() { return poll < _pollDrawn || _downloadState === 'ready'; }
    window.MM.api.get(url, { hold: true })
      .then(function (data) {
        _polling = false;
        if (late()) return;
        try { sessionStorage.removeItem(RELOADED_KEY); } catch (e) { /* storage blocked */ }
        /* The server hands out a replacement before the current poll token expires. */
        if (data.poll_token) _pollToken = data.poll_token;
        /* The service did not answer: what is drawn is the last it said. */
        if (!data.state || data.state === 'unknown') return;
        _lastData = data;
        _lastAt = Date.now();
        _pollDrawn = poll;
        if (data.state === 'stopped') {
          _pollStopped = true;
          _stopPolling();
          fail(false, 'The download was stopped.', 'Ask whoever sent you this link.');
          return;
        }
        draw(data);
        if (data.state === 'ready' && !data.arriving) {
          _downloadState = 'ready';
          _stopPolling();
        }
      })
      .catch(function (err) {
        _polling = false;
        if (late()) return;
        if (err instanceof window.MM.api.APIError && err.status === 401) {
          /* The poll token ran out while the tab sat hidden: a reload brings a fresh one. */
          if (reloadOnce()) return;
          _pollStopped = true;
          _stopPolling();
          showReloadNotice();
        } // any other passes, and the next tick asks again
      });
  }

  window.MM.reach.watch(function () {
    if (_pollInterval === null) return;
    if (window.MM.reach.lost()) {
      var away = window.MM.reach.words(_lastAt);
      sentence('', away.title + '. ' + away.line);
    } else if (_lastData) draw(_lastData);
  });

  /* True when the page is reloading; false when it already did once for this. */
  function reloadOnce() {
    try {
      if (sessionStorage.getItem(RELOADED_KEY)) return false;
      sessionStorage.setItem(RELOADED_KEY, '1');
    } catch (e) { return false; }
    location.reload();
    return true;
  }

  /* Polling can no longer authenticate: keep the last progress on screen and
     tell the visitor to reload, rather than leaving a fill that silently stops. */
  function showReloadNotice() {
    var node = flow.firstElementChild;
    if (node) node.classList.remove('is-live');
    sentence('', 'Updates have stopped. ', function (to) {
      to.appendChild(el('a', 'share-link', 'Reload the page', { href: '' }));
      to.appendChild(document.createTextNode(' to see where it is now.'));
    });
    announce('Updates have stopped. Reload the page to see where it is now.');
  }

  /* The request did not go through: the button offers what can be done, and why it did not is under it. */
  function fail(retry, what, why) {
    glide(function () {
      var node = retry ? getPill('Try again', icon('i-rotate-right'))
        : pill('a', 'again', 'Reload this page', icon('i-rotate-right'));
      if (!retry) node.setAttribute('href', '');
      node.setAttribute('aria-describedby', 'dl-say');
      _lineKey = '';
      sentence('', '', function (to) {
        to.classList.add('share-say--bad');
        to.setAttribute('role', 'alert');
        to.appendChild(icon('i-circle-exclamation'));
        to.appendChild(el('b', '', what || 'Couldn’t start the download.'));
        if (why) to.appendChild(document.createTextNode(' ' + why));
      });
      _episodesKey = '';
      episodes.textContent = '';
    });
  }

  function showRefusal(err) {
    var told = err.data || {};
    var status = err.status || 0;
    if (told.setup) {
      if (told.poll_token) noted(told.setup);
      else fail(false, '', told.setup);
      return;
    }
    /* A reason of the person's own, which names no service. */
    if (told.why) { fail(false, '', told.why); return; }
    if (status === 409 && told.poll_token) {
      /* The token is for the listing that is held, which may not be the link's own. */
      _tmdbId = told.tmdb_id || _tmdbId;
      // One that cannot play gets no Play, though it is told as in the library.
      if (told.download_state === 'queued' || told.unplayable) follow(told.poll_token, true, told.notify_by_email === true, told.kept_out, told.unplayable);
      else if (told.download_state === 'in_library') {
        playPill();
        sentence('', ['Already in the library.', told.kept_out].filter(Boolean).join(' '));
      } else {
        var focused = flow.contains(document.activeElement);
        noPill();
        sentence('', ['Already on the list. There is nothing to download for it right now.', told.kept_out].filter(Boolean).join(' '));
        line.setAttribute('tabindex', '-1');
        if (focused) line.focus({ preventScroll: true });
      }
      return;
    }
    if (status === 409) {
      fail(false, 'This link has been used already.', 'Reload the page to see where the download is.');
      return;
    }
    /* The server's own words are an admin's: they name the services behind it. */
    if (status && status !== 429 && status < 500) {
      fail(false, '', status === 410 ? 'This link does not work any more.' : 'Ask whoever sent you this link.');
      return;
    }
    /* No answer: whether it was started is not known. */
    if (status) fail(true, '', 'Try again in a moment.');
    else fail(true, window.MM.api.messageOf(err, 'Try again in a moment.'));
  }

  act.addEventListener('click', function (e) {
    var button = e.target.closest('[data-dl]');
    if (button) press(button);
  });

  if (_downloadState === 'queued' && _tmdbId) {
    pollStatus();
    _startPolling();
  }
}());
