/* Title page: an opened season. Its own words and Watched mark, what an admin can do to it, and
 * its episodes 25 at a time, those not here among them. On window.MM.title.episodes; drawn by
 * title/seasons.js into the season's fold, in place. Needs watch/core.js and title/go.js.
 */
(function () {
  'use strict';

  var MM = window.MM;
  MM.title = MM.title || {};

  var STEP = 25;
  var PARTS_FROM = 30; // a season longer than this comes 25 at a time
  // What Look now says of a season a copy of which is already in hand, by its part's state.
  var COMING = {
    downloading: 'It’s already downloading.', almost_ready: 'It’s already downloading.',
    queued: 'A copy is already in the queue.', paused: 'A copy is already in the queue.', waiting_for_space: 'A copy is already in the queue.'
  };
  var loaded = {};     // by season number: { data, error, busy, gen, sig, range, jumpTo }
  var fetching = {};   // the admin's switches pressed and not yet read back, by "season" or "season|episode"
  var looking = {};    // by season number: true while Look now is on its way, else whether it searched
  var had = {};        // by season number: what was on its way when Look now was pressed, said at once
  var removing = {};   // by season number: its Delete on its way, {visit, state, drop}; state as deleteSeasons says it
  var getting = {};    // by season number: the press for lost files that is on its way, as its episodes

  function page() { return MM.title.page; }
  var el = MM.dom.el;
  function core() { return window.MMWatch.core; }
  function kit() { return MM.title.seasons; }

  function at(number) { return loaded[number] || (loaded[number] = { gen: 0, range: null }); }

  /* *was*: what `kept` gave of a title left earlier, for a Back to it. */
  function reset(was) {
    loaded = was || {};
    // What was still being read as it was left has gone unheard: it is read again.
    Object.keys(loaded).forEach(function (n) { loaded[n].busy = loaded[n].error = false; });
    getting = {};
    fetching = {};
    looking = {};
    had = {};
    Object.keys(removing).forEach(function (n) { if (removing[n].drop) removing[n].drop(); });
    removing = {};
  }

  /* What of the season's state would make its list another one. */
  function sigOf(s) {
    var now = s.now || {};
    return [now.have, now.out, now.all, now.stopped].join();
  }

  function url(number, words) {
    return '/api/watch/title/' + encodeURIComponent(kit().ref()) + '/season/' + number + (words ? '?words=1' : '');
  }

  /* The season the title's own answer already read, where nothing of it is missing. */
  function seeded(s) {
    var d = page().data();
    var whole = !s.now || s.now.have === null || s.now.have >= s.now.all;
    if (!whole || !s.selected || !d.episodes) return null;
    return { key: s.key, watched: s.watched, summary: s.summary, year: s.year, episodes: d.episodes, missing: [], words_pending: d.words_pending };
  }

  function load(s) {
    var c = at(s.number);
    var gen = ++c.gen;
    c.busy = true;
    c.error = false;
    c.sig = sigOf(s);
    MM.api.get(url(s.number)).then(function (got) {
      if (loaded[s.number] !== c || gen !== c.gen) return;
      c.busy = false;
      c.data = got;
      kit().redraw();
      if (got.words_pending) words(s.number, c, gen);
    }, function () {
      if (loaded[s.number] !== c || gen !== c.gen) return;
      c.busy = false;
      c.error = true;
      kit().redraw();
    });
  }

  /* The descriptions TMDB has, which are only waited for when asked for. */
  function words(number, c, gen) {
    MM.api.get(url(number, true)).then(function (got) {
      if (loaded[number] !== c || gen !== c.gen) return;
      var told = {};
      (got.episodes || []).forEach(function (e) { told[e.key] = e; });
      (c.data.episodes || []).forEach(function (e) {
        var t = told[e.key] || {};
        e.summary = t.summary || e.summary;
        e.aired = t.aired || e.aired;
      });
      c.data.summary = got.summary || c.data.summary;
      c.data.year = got.year || c.data.year;
      kit().redraw();
    }, function () {});
  }

  /* What was read may no longer be so: an open season is read again as it is next drawn. */
  function stale() {
    Object.keys(loaded).forEach(function (n) { loaded[n].sig = null; });
  }

  /* The held episodes and the missing ones as one list, by number. */
  function rows(data) {
    var held = data.episodes || [];
    var have = {};
    held.forEach(function (e) { have[e.number] = true; });
    return held.map(function (e) { return { n: e.number, held: e }; })
      .concat((data.missing || []).filter(function (m) { return !have[m.number]; })
        .map(function (m) { return { n: m.number, miss: m }; }))
      .sort(function (a, b) { return a.n - b.n; });
  }

  function isNext(e) {
    var play = (page().data() || {}).play;
    return !!play && play.href === e.href && !e.watched;
  }

  /* Which 25 are on show: at first those with the episode that plays next. */
  function range(c, list) {
    if (c.range === null) {
      var next = 0;
      list.forEach(function (r, i) { if (r.held && isNext(r.held)) next = i; });
      c.range = Math.floor(next / STEP);
    }
    return list.length > PARTS_FROM ? Math.min(c.range, Math.ceil(list.length / STEP) - 1) : 0;
  }

  /* Bring *episode* of a season into the 25 on show. */
  function show(number, episode) {
    at(number).jumpTo = episode;
  }

  /* ── The panel ── */

  function draw(box, s) {
    var c = at(s.number);
    var panel = box.firstChild;
    if (!panel || panel.getAttribute('data-season') !== String(s.number)) {
      box.textContent = '';
      panel = box.appendChild(el('div', 'ttl__season', null, { 'data-season': s.number }));
    }
    if (!c.busy && !c.error && (!c.data || c.sig !== sigOf(s))) {
      var seed = c.data ? null : seeded(s);
      if (seed) {
        c.data = seed;
        c.sig = sigOf(s);
        if (seed.words_pending) words(s.number, c, c.gen);
      } else load(s);
    }
    var parts = [];
    if (c.data) {
      parts.push(['about', function () { return el('div', 'ttl__season-about'); }, function (node) { about(node, s, c); }]);
    }
    if (page().admin) parts.push(['tools', function () { return el('div', 'st'); }, function (node) { tools(node, s); }]);
    if (!c.data) {
      parts.push(c.error
        ? ['failed', function () { return failed(s.number); }, function () {}]
        : ['wait', skeleton, function () {}]);
    } else {
      var list = rows(c.data);
      if (c.jumpTo != null) {
        list.forEach(function (r, i) { if (r.n === c.jumpTo) c.range = Math.floor(i / STEP); });
        delete c.jumpTo;
      }
      var gone = again(c.data);
      if (gone.length > 1) {
        parts.push(['lost', function () { return el('div', 'st st--lost', [el('p', 'st__said', null, { role: 'status' }), againButton()]); }, function (node) {
          kit().text(node.firstChild, MM.title.words.lost(gone.length));
          paintAgain(node.lastChild, s, gone, 'Get them again', 'Get the lost episodes of ' + s.name + ' again');
        }]);
      }
      var part = range(c, list);
      if (list.length > PARTS_FROM) {
        parts.push(['range', function () { return el('div', 'ep-range', null, { role: 'group', 'aria-label': 'Which episodes' }); },
          function (node) { pills(node, c, list, part); }]);
      }
      var from = list.length > PARTS_FROM ? part * STEP : 0;
      var shown = list.length > PARTS_FROM ? list.slice(from, from + STEP) : list;
      parts.push(['list', function () { return el('ul', 'watch-episodes'); }, function (node) {
        node.setAttribute('aria-label', s.name + ' episodes');
        kit().keyed(node, shown, function (r) { return (r.held ? 'h' : 'm') + r.n; }, function (r) {
          return r.held ? heldRow(r.held, s.number) : missingRow();
        }, function (li, r) {
          if (r.held) paintHeld(li, r.held);
          else paintMissing(li, s, r.miss);
        });
      }]);
    }
    kit().keyed(panel, parts, function (p) { return p[0]; }, function (p) { return p[1](); }, function (node, p) { p[2](node); });
  }

  function skeleton() {
    var box = el('div', 'ttl-epskels', null, { 'aria-hidden': 'true' });
    for (var i = 0; i < 3; i++) {
      var row = el('div', 'ttl-epskel', el('span', 'skel ttl-epskel__thumb'));
      row.appendChild(el('div', 'ttl-skel-lines', ['38%', '22%'].map(function (w) {
        var line = el('span', 'skel skel--line');
        line.style.width = w;
        return line;
      })));
      box.appendChild(row);
    }
    return box;
  }

  function failed(number) {
    var retry = el('button', 'ttl-link', 'Try again', { type: 'button' });
    retry.addEventListener('click', function () {
      at(number).error = false;
      kit().redraw();
      kit().focus(number);
    });
    return el('p', 'sl-fail', ['Couldn’t load these episodes. ', retry], { role: 'status' });
  }

  /* The season's line of facts with its Watched mark, and its own words. */
  function about(box, s, c) {
    var data = c.data;
    // The season's row already counts its episodes.
    var count = data.episode_count || (data.episodes || []).length;
    var line = box.firstChild || box.appendChild(el('div', 'ttl__season-line', el('p', 'ttl__season-facts')));
    kit().text(line.firstChild, data.year ? String(data.year) : '');
    var mark = core().markOf({ mark_kind: 'season', mark_key: data.key });
    var button = line.querySelector('.mk-season');
    if (button && button.getAttribute('data-mark-toggle') !== mark) { button.remove(); button = null; }
    if (mark && !button && count) {
      button = line.appendChild(core().markWords(mark, data.watched, s.name, count));
      button.setAttribute('data-mark-ref', page().data().library_ref);
    } else if (button) pressed(button, data.watched);
    var text = box.querySelector('.ttl__season-text');
    var summary = data.summary && data.summary !== page().data().overview ? data.summary : '';
    if (summary && !text) {
      text = box.appendChild(el('p', 'ttl__season-text ttl-clamp', null, { id: 'sl-about-' + s.number }));
      box.appendChild(more(text, box, s.name));
    }
    if (text) {
      kit().text(text, summary);
      clamp(box, text);
    }
  }

  /* A mark whose change is still on its way already shows what it will be. */
  function pressed(button, watched) {
    if (button.getAttribute('aria-busy') !== 'true') button.setAttribute('aria-pressed', watched ? 'true' : 'false');
  }

  /* Opens the rest of a description. */
  function more(text, holder, name) {
    var b = el('button', 'ttl-more', 'More', { type: 'button', 'aria-controls': text.id, 'aria-expanded': 'false', 'aria-label': 'More about ' + name });
    b.addEventListener('click', function () {
      var open = holder.classList.toggle('is-open');
      b.textContent = open ? 'Less' : 'More';
      b.setAttribute('aria-label', (open ? 'Less' : 'More') + ' about ' + name);
      b.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    return b;
  }

  /* Whether *text* is cut off, and how high it is in full, for it to ease open. Measured once drawn,
     and again as its width changes; one that is not on show waits until it is. */
  function clamp(holder, text) {
    if (text.clamped === text.textContent || !sizes) return;
    text.clamped = text.textContent;
    text.holder = holder;
    text.wide = 0;
    // Observed anew, it is told its width again.
    sizes.unobserve(text);
    sizes.observe(text);
  }

  var sizes = window.ResizeObserver ? new window.ResizeObserver(function (entries) {
    var due = entries.filter(function (entry) {
      var width = entry.contentRect.width;
      if (!width || width === entry.target.wide) return false;
      entry.target.wide = width;
      return true;
    }).map(function (entry) { return entry.target; });
    if (due.length) window.requestAnimationFrame(function () { measure(due); });
  }) : null;

  /* All are read before any is written, so that a long season is laid out once. */
  function measure(texts) {
    texts.map(function (text) {
      return { text: text, full: text.scrollHeight, line: parseFloat(window.getComputedStyle(text).lineHeight) };
    }).forEach(function (m) {
      m.text.style.setProperty('--full', m.full + 'px');
      m.text.holder.classList.toggle('is-long', m.full > 2 * m.line + 2);
    });
  }

  function pills(box, c, list, part) {
    var spans = [];
    for (var i = 0; i * STEP < list.length; i++) spans.push(i);
    kit().keyed(box, spans, String, function (i) {
      var b = el('button', 'fpill', null, { type: 'button' });
      b.addEventListener('click', function () {
        c.range = i;
        kit().redraw();
      });
      return b;
    }, function (b, i) {
      kit().text(b, list[i * STEP].n + ' to ' + list[Math.min(list.length, (i + 1) * STEP) - 1].n);
      b.classList.toggle('on', i === part);
      kit().attr(b, 'aria-pressed', i === part ? 'true' : 'false');
    });
  }

  /* ── An episode that is here ── */

  function heldRow(e, number) {
    var safe = core().safePath;
    var li = el('li', 'watch-eprow');
    var a = li.appendChild(el('a', 'watch-ep', el('span', 'watch-ep__num', e.number)));
    var thumb = a.appendChild(el('span', 'watch-ep__thumb', MM.dom.icon('i-film', 'watch-ep__noart')));
    var src = safe(e.thumb_url);
    if (src) thumb.appendChild(el('img', null, null, { src: src, alt: '', loading: 'lazy', 'data-broken-on-error': '' }));
    thumb.appendChild(el('span', 'watch-ep__play', MM.dom.icon('i-play')));
    a.appendChild(el('span', 'watch-ep__text', [el('span', 'watch-ep__title'), el('span', 'watch-ep__meta')]));
    var end = li.appendChild(el('div', 'ep-end'));
    var mark = core().markOf({ mark_kind: 'episode', mark_key: e.key });
    if (mark) {
      var b = end.appendChild(core().markToggle(mark, e.watched, e.title || 'Episode ' + e.number));
      b.setAttribute('data-mark-ref', page().data().library_ref);
    }
    var dots = end.appendChild(el('button', 'ep-more', MM.dom.icon('i-ellipsis'),
      { type: 'button', 'aria-haspopup': 'dialog', 'aria-label': 'More for episode ' + e.number }));
    dots.addEventListener('click', function () {
      var item = { key: e.key, title: page().data().title, episode: { number: e.number, title: e.title }, art: safe(e.thumb_url) || undefined };
      // An admin's sheet has the file too.
      if (MM.title.manage) item.file = MM.title.manage.file(number, e.number) || undefined;
      MM.title.more.open(item, dots);
    });
    return li;
  }

  function facts(e) {
    var said = [];
    if (e.minutes) said.push(MM.dom.minutes(e.minutes));
    // A date alone is read as UTC midnight, the day before west of it.
    var aired = e.aired ? new Date(e.aired + 'T12:00:00') : null;
    if (aired) said.push((aired > Date.now() ? 'Airs ' : '') + MM.dom.day(aired));
    if (e.state === 'in_progress' && e.minutes_left) said.push(MM.dom.minutes(e.minutes_left) + ' left');
    return said;
  }

  function paintHeld(li, e) {
    var a = li.querySelector('.watch-ep');
    var next = isNext(e);
    var begun = e.state === 'in_progress';
    var mark = li.querySelector('.mk-ep');
    // A mark on its way has already drawn what the row will be.
    var watched = mark && mark.getAttribute('aria-busy') === 'true' ? mark.getAttribute('aria-pressed') === 'true' : !!e.watched;
    if (mark) pressed(mark, e.watched);
    var sig = JSON.stringify([e.title, e.href, e.minutes, e.aired, e.state, e.minutes_left, e.progress_pct, e.summary, next, watched]);
    if (li.drawnAs === sig) return;
    li.drawnAs = sig;
    kit().attr(a, 'href', core().safePath(e.href) || '#');
    a.classList.toggle('watch-ep--in-progress', begun);
    a.classList.toggle('watch-ep--next', next);
    var thumb = a.querySelector('.watch-ep__thumb');
    var bar = thumb.querySelector('.watch-bar');
    if (begun && e.progress_pct) {
      bar = bar || thumb.appendChild(el('progress', 'watch-bar', null, { max: 100, 'aria-hidden': 'true' }));
      bar.value = e.progress_pct;
    } else if (bar) bar.remove();
    var text = a.querySelector('.watch-ep__text');
    var state = text.querySelector('.watch-ep__state');
    var label = next ? (begun ? 'Continue' : 'Next up') : begun ? 'In progress' : '';
    if (label && !state) {
      state = el('span', 'watch-ep__state watch-ep__state--active');
      text.insertBefore(state, text.firstChild);
      state.after(el('span', 'sr-only', ', '));
    } else if (!label && state) {
      state.nextSibling.remove();
      state.remove();
      state = null;
    }
    if (state) state.textContent = label;
    var title = text.querySelector('.watch-ep__title');
    title.textContent = e.title || 'Episode ' + e.number;
    core().rowWatched(li, watched);
    var meta = text.querySelector('.watch-ep__meta');
    meta.textContent = '';
    facts(e).forEach(function (fact, i) {
      if (i) meta.appendChild(document.createTextNode(' '));
      meta.appendChild(el('span', 'watch-ep__fact', fact));
    });
    describe(li, a, e);
  }

  function describe(li, a, e) {
    var about = a.querySelector('.watch-ep__about');
    if (!e.summary) return;
    if (!about) {
      // The link's description, not a part of its name.
      about = a.appendChild(el('span', 'watch-ep__about ttl-clamp', null, { id: 'sl-ep-' + e.key, 'aria-hidden': 'true' }));
      a.setAttribute('aria-describedby', about.id);
      var button = more(about, li, e.title || 'Episode ' + e.number);
      button.classList.add('watch-ep__more');
      a.after(button);
    }
    about.textContent = e.summary;
    clamp(a, about);
  }

  /* ── An episode that is not here ── */

  function missingRow() {
    return el('li', 'ep-miss', [el('span', 'ep-miss__n'), el('span', 'ep-miss__t', [el('b'), el('small')])]);
  }

  /* ── Lost files ── */

  /* The numbers of the season's episodes whose lost files can be got again. */
  function again(data) {
    if (!MM.title.words.takes(page().now() || {})) return [];
    return (data.missing || []).filter(function (m) { return m.again; }).map(function (m) { return m.number; });
  }

  function againButton() { return pressable(el('button', 'btn btn--sm tl-get', el('span'), { type: 'button' })); }

  function paintAgain(button, s, numbers, words, label) {
    var busy = getting[s.number] === numbers.join();
    kit().text(button.firstChild, busy ? 'Checking…' : words);
    kit().attr(button, 'aria-label', label);
    kit().attr(button, 'aria-busy', busy ? 'true' : null);
    kit().attr(button, 'aria-disabled', getting[s.number] ? 'true' : null);
    button.press = function () { getAgain(s, numbers); };
  }

  /* One press of a season at a time: the server looks at the disk before it lets a file go. */
  function getAgain(s, numbers) {
    var n = s.number;
    if (getting[n]) return;
    getting[n] = numbers.join();
    var mine = getting;
    function done() {
      if (mine !== getting) return false;
      delete getting[n];
      at(n).sig = null;
      return true;
    }
    kit().fail(n, '');
    MM.api.post('/api/watch/title/' + encodeURIComponent(kit().ref()) + '/again', { season: n, episodes: numbers }).then(function (got) {
      if (!done()) return;
      if (got.back || got.joined) core().toast(got.message, { variant: 'info' });
      page().refresh();
      kit().redraw();
    }, function (err) {
      if (!done()) return;
      // What it was pressed on may be stopped or gone since.
      page().refresh();
      kit().fail(n, core().viewerRefusal(err) || MM.api.messageOf(err, 'Couldn’t get it again. Try again.'));
    });
  }

  function paintMissing(li, s, m) {
    var row = page().admin ? cardRow(s.number) : null;
    var on = page().admin && m.wanted !== undefined ? wanted(m.number, s, m.wanted) : null;
    li.setAttribute('data-episode', m.number);
    kit().text(li.querySelector('.ep-miss__n'), String(m.number));
    var title = li.querySelector('b');
    kit().text(title, m.title || 'No name yet');
    title.classList.toggle('is-un', !m.title);
    // Just switched off, by itself or with its season, it says so before the server does.
    // One that is here still says why it does not play.
    var off = on === false || (stopping(s) && /^(looking|moving)$/.test(m.state));
    var state = off && !m.why ? 'stopped' : m.state;
    kit().text(li.querySelector('small'), MM.title.words.episode({ number: m.number, title: m.title, day: m.day, state: state, why: m.why }, s.now || {}, page().now()));
    var get = li.querySelector('.tl-get');
    if (again({ missing: [m] }).length) {
      paintAgain(get || li.appendChild(againButton()), s, [m.number], MM.title.words.again, 'Get episode ' + m.number + ' again');
    } else if (get) get.remove();
    var tog = li.querySelector('.tog');
    // Of a season that is not fetched there is nothing to switch.
    if (on === null || !row || !wanted(null, s, row.wanted)) {
      if (tog) tog.remove();
      return;
    }
    tog = tog || li.appendChild(pressable(toggle()));
    tog.classList.toggle('on', on);
    kit().attr(tog, 'aria-checked', on ? 'true' : 'false');
    kit().attr(tog, 'aria-label', 'Fetch episode ' + m.number);
    tog.press = function () { flip(s, m.number, !on); };
  }

  /* A control that stays through every redraw: what a press of it does is set by each. */
  function pressable(node) {
    node.addEventListener('click', function () { node.press(); });
    return node;
  }

  function toggle() {
    var tog = el('span', 'tog', null, { role: 'switch', tabindex: '0' });
    tog.addEventListener('keydown', function (e) {
      if (e.key !== ' ' && e.key !== 'Enter') return;
      e.preventDefault();
      tog.press();
    });
    return tog;
  }

  /* ── The admin's switches ── */

  /* The season's row of the admin's card: whether it is wanted, and the library's own of it. */
  function cardRow(number) {
    var engine = (page().facts() || {}).engine;
    return (engine && engine.seasons || []).filter(function (one) { return one.number === number; })[0] || null;
  }

  /* What a switch shows: what was pressed, until what is read says the same. */
  function wanted(episode, s, read) {
    var key = episode === null ? String(s.number) : s.number + '|' + episode;
    var press = fetching[key];
    if (press && press.sent && (press.on === !!read || press.from !== readFrom(s.number, episode))) delete fetching[key];
    return fetching[key] ? fetching[key].on : !!read;
  }

  /* The answer that says whether a season, or an episode of it, is wanted: one read after a press
     was sent holds, whatever it says. */
  function readFrom(number, episode) { return episode === null ? page().facts() : at(number).data; }

  /* The seasons' switches are held to what is read, whether a season is drawn open or not. */
  function settle() {
    if (page().facts()) Object.keys(fetching).filter(function (key) { return /^\d+$/.test(key); }).forEach(function (key) {
      var row = cardRow(Number(key));
      if (row) wanted(null, { number: Number(key) }, row.wanted);
    });
  }

  /* Whether the season was just switched off. What is being put in its place can no longer be stopped. */
  function stopping(s) {
    var press = fetching[String(s.number)];
    var part = (s.now || {}).part;
    return !!press && !press.on && !(part && part.state === 'almost_ready');
  }

  /* The season's `now`: of one just switched off, as it will be once that is sent. */
  function stands(s) {
    settle();
    if (!stopping(s)) return s.now;
    return Object.assign({}, s.now, {
      part: null, coming: [], asked: false, askable: false, stopped: s.now.all || s.now.out,
      status: /^(held|partly_held|not_out)$/.test(s.now.status) ? s.now.status : 'not_asked'
    });
  }

  /* What asks once more for all of the season, or of its episodes, that is wanted now. */
  function askedNow(s, episode) {
    if (episode !== null) return { wanted: true, season: s.number, episodes: [episode] };
    if (!(s.now || {}).stopped) return { wanted: true, season: s.number };
    var missing = (at(s.number).data || {}).missing || [];
    return { wanted: true, season: s.number, episodes: missing.filter(function (m) { return m.wanted; }).map(function (m) { return m.number; }) };
  }

  /* Fetch, or stop fetching, a season or one episode of it. It is sent at the press. */
  function flip(s, episode, on) {
    var back = on ? null : askedNow(s, episode);
    send(s, episode, on, episode === null ? { wanted: on, season: s.number } : { wanted: on, season: s.number, episodes: [episode] }, back);
  }

  function send(s, episode, on, body, back) {
    var key = episode === null ? String(s.number) : s.number + '|' + episode;
    var before = fetching[key] && fetching[key].request;
    var press = fetching[key] = { on: on, sent: false };
    var ref = kit().ref();
    var was = page().now();
    var mine = loaded;
    function post(what) { return MM.api.post('/api/watch/manage/' + encodeURIComponent(ref) + '/wanted', what); }
    function undo() {
      if (mine !== loaded) {
        post(back);
        return;
      }
      send(s, episode, true, back);
      // The toast takes its Undo with it: the focus goes back to the switch, not to the title's top.
      kit().focus(s.number, episode === null ? '.st__f .tog' : '[data-episode="' + episode + '"] .tog');
    }
    kit().fail(s.number, '');
    // One press of this switch at a time.
    press.request = before ? before.then(function () { return post(body); }, function () { return post(body); }) : post(body);
    press.request.then(function () {
      if (!on) MM.title.go.cancelled(ref, was, undo);
      if (mine !== loaded) return;
      press.sent = true;
      press.from = readFrom(s.number, episode);
      at(s.number).sig = null;
      page().refresh();
      kit().redraw();
    }, function (err) {
      if (mine !== loaded) return;
      if (fetching[key] === press) delete fetching[key];
      kit().fail(s.number, MM.api.messageOf(err, 'Couldn’t change that. Try again.'));
    });
    kit().redraw();
  }

  /* Without upgrades a season that is all here has nothing to fetch. */
  function upgrades() {
    var engine = page().facts().engine;
    return engine.profiles.some(function (p) {
      return p.upgrades && (engine.profile_id === null ? p.name === engine.library_profile : p.id === engine.profile_id);
    });
  }

  function lookNow(s) {
    var number = s.number;
    if (looking[number] === true) return;
    looking[number] = true;
    had[number] = COMING[((s.now || {}).part || {}).state];
    var mine = looking;
    kit().fail(number, '');
    MM.api.post('/api/watch/manage/' + encodeURIComponent(kit().ref()) + '/search', { season: number }).then(function (got) {
      if (mine !== looking) return;
      looking[number] = got.searching === false ? 'none' : 'searched';
      page().refresh();
      kit().redraw();
    }, function (err) {
      if (mine !== looking) return;
      delete looking[number];
      kit().fail(number, MM.api.messageOf(err, 'Couldn’t look just now. Try again.'));
    });
    kit().redraw();
  }

  /* What a Look now came to, once it has: nothing to look for, or why nothing was found. */
  function lookedSaid(s) {
    var part = s.now && s.now.part;
    if (had[s.number] && part && COMING[part.state]) return COMING[part.state];
    if (looking[s.number] === 'none') return 'Nothing is missing.';
    if (looking[s.number] !== 'searched' || !part || part.looking || !/^(searching|stuck|given_up)$/.test(part.state)) return '';
    return MM.title.words.told(part, page().admin, page().now().outage);
  }

  /* The row over the episodes: fetch this season, look now, keep, delete. */
  function tools(box, s) {
    var now = s.now || {};
    var row = cardRow(s.number);
    var engine = (page().facts() || {}).engine;
    var here = kit().here(s);
    var miss = now.all !== null && now.all !== undefined && now.have < now.all;
    var on = !!row && wanted(null, s, row.wanted);
    var parts = [];
    var held = here && (at(s.number).data || {}).episodes || [];
    // The row's place, held till an admin's facts say what it offers.
    if (page().admin && page().facts() === undefined && here) {
      parts.push(['wait-fetch', function () { return el('span', 'st__f is-wait', el('span', 'tog')); }, function () {}]);
      // Its episodes' own press holds the line of buttons by itself.
      if (!held.length) parts.push(['wait-acts', function () { return el('span', 'st__acts is-wait', el('span', 'yo-mini st-b', '\u00a0')); }, function () {}]);
    }
    if (engine && row && now.refusal !== 'not_listed' && !now.evicted && (miss || upgrades())) {
      parts.push(['fetch', function () {
        // The words press the switch too.
        var label = pressable(el('div', 'st__f', [toggle(), el('span')]));
        label.firstChild.press = function () { label.press(); };
        return label;
      }, function (label) {
        var tog = label.firstChild;
        var words = miss ? 'Fetch this season' : 'Fetch better copies';
        kit().text(label.lastChild, words);
        tog.classList.toggle('on', on);
        kit().attr(tog, 'aria-checked', on ? 'true' : 'false');
        kit().attr(tog, 'aria-label', (miss ? 'Fetch ' : 'Fetch better copies of ') + s.name);
        label.press = function () { flip(s, null, !on); };
      }]);
    }
    var acts = [];
    if (engine && miss && on && now.status !== 'not_out') acts.push('look');
    var library = row && row.id;
    var showKept = ((page().facts() || {}).keep || {}).state === 'show_kept';
    var kept = showKept || !!(row && row.keep);
    if (here && library) {
      acts.push('keep');
      if (!kept) acts.push('delete');
    }
    if (held.length) acts.push('more');
    if (acts.length) {
      parts.push(['acts', function () { return el('span', 'st__acts'); }, function (span) {
        kit().keyed(span, acts, String, function (act) {
          if (act === 'more') return pressable(el('button', 'ep-more', MM.dom.icon('i-ellipsis'), { type: 'button', 'aria-haspopup': 'dialog', 'aria-label': 'More for ' + s.name }));
          var b = pressable(el('button', 'yo-mini st-b', [el('span', 'st-b__ico'), el('span')], { type: 'button' }));
          if (act === 'delete') b.setAttribute('data-bad', '');
          return b;
        }, function (b, act) {
          if (act === 'more') {
            b.press = function () { languages(s, held, b); };
            return;
          }
          var sent = act === 'delete' && removalOf(s.number) ? removing[s.number].state : false;
          var busy = sent || (act === 'look' && looking[s.number] === true);
          var face = {
            look: [busy ? 'Looking…' : 'Look now', 'i-magnifying-glass'],
            keep: [kept ? 'Kept' : 'Keep', 'i-lock'],
            delete: [sent === 'asking' ? 'Asking…' : sent ? 'Deleting…' : 'Delete', 'i-trash-can']
          }[act];
          kit().text(b.lastChild, face[0]);
          var ico = busy ? 'spin' : face[1];
          if (b.firstChild.getAttribute('data-ico') !== ico) {
            b.firstChild.setAttribute('data-ico', ico);
            b.firstChild.textContent = '';
            b.firstChild.appendChild(busy ? el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }) : MM.dom.icon(ico));
          }
          kit().attr(b, 'aria-label', act === 'look' ? face[0] + ' for ' + s.name : face[0] + ' ' + s.name);
          kit().attr(b, 'aria-busy', sent ? 'true' : null);
          if (act !== 'look') b.setAttribute('aria-haspopup', 'dialog');
          b.press = function () {
            if (act === 'look') lookNow(s);
            else if (act === 'keep') keep(s, row, b);
            else remove(s, row, b);
          };
        });
      }]);
    }
    var said = lookedSaid(s) || MM.title.words.copyOf(now, page().admin, page().now() || {});
    if (said) {
      parts.push(['said', function () { return el('p', 'st__said', null, { role: 'status' }); }, function (p) { kit().text(p, said); }]);
    }
    kit().keyed(box, parts, function (p) { return p[0]; }, function (p) { return p[1](); }, function (node, p) { p[2](node); });
    box.hidden = !parts.length;
  }

  /* Its copies are asked for by the episode that plays next, and what each of them has is read. */
  function languages(s, held, opener) {
    var next = held.filter(function (e) { return !e.watched; })[0] || held[0];
    MM.title.more.open({
      key: next.key, title: page().data().title, episode: { number: next.number, title: next.title }, art: core().safePath(next.thumb_url) || undefined,
      season: { name: s.name, keys: held.map(function (e) { return e.key; }) }
    }, opener);
  }

  /* The dialogs say their own refusals and read the page again after a change. */
  function keep(s, row, opener) {
    window.MMWatch.admin.keepShow(row.id, page().data().title, null, s.number, opener);
  }

  /* Which opening of the title is on show. */
  function visit() { return page().visit ? page().visit() : null; }

  /* Season *number*'s Delete on its way, unless it was pressed before the title was left. */
  function removalOf(number) {
    var held = removing[number];
    return held && held.visit === visit() ? held : null;
  }

  function remove(s, row, opener) {
    var n = s.number;
    if (removalOf(n)) return; // its button says it is asking, or deleting
    var mine = removing[n] = { visit: visit(), state: false, drop: null };
    function say(state, drop) {
      if (removing[n] !== mine) return;
      mine.state = state;
      mine.drop = drop || null;
      kit().redraw();
    }
    window.MMWatch.admin.deleteSeasons(page().data().library_ref.slice('show-'.length), page().data().title, [{ id: row.id, number: n }], opener, false, say)
      .then(function () {
        if (removing[n] !== mine) return;
        delete removing[n];
        kit().redraw();
      });
  }

  MM.title.episodes = { draw: draw, reset: reset, kept: function () { return loaded; }, stale: stale, show: show, stands: stands };
})();
