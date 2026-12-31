/* Title page: the season on show. Its own words, and its episodes, those not here among them: the
 * watched ones before Next up folded into one row, the rest 25 at a time. And what an admin does to
 * the season. On window.MM.title.episodes; drawn by title/seasons.js, in place. Needs watch/core.js,
 * title/go.js and title/more.js.
 */
(function () {
  'use strict';

  var MM = window.MM;
  MM.title = MM.title || {};

  var STEP = 25;
  var PARTS_FROM = 30; // a season longer than this comes 25 at a time
  var loaded = {};     // by season number: { data, error, busy, gen, sig, range, jumpTo }
  var fetching = {};   // the admin's switches pressed and not yet read back, by "season" or "season|episode"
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
    Object.keys(removing).forEach(function (n) { if (removing[n].drop) removing[n].drop(); });
    removing = {};
  }

  /* What of the season's state would make its list another one. */
  function sigOf(s) {
    var now = s.now || {};
    return [now.have, now.out, now.all, now.stopped, now.asked].join();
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
    // Where each leads back to differs; the episode is in the path.
    return !!play && play.href.split('?')[0] === String(e.href).split('?')[0] && !e.watched;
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

  /* *strip*, where the season is not wholly here, paints what stands over its episodes. */
  function draw(box, s, strip) {
    var c = at(s.number);
    var panel = box.firstChild;
    if (!panel || panel.getAttribute('data-season') !== String(s.number)) {
      box.textContent = '';
      panel = box.appendChild(el('div', 'ttl__season', null, { 'data-season': s.number }));
    }
    var readable = kit().openable(s);
    if (readable && !c.busy && !c.error && (!c.data || c.sig !== sigOf(s))) {
      var seed = c.data ? null : seeded(s);
      if (seed) {
        c.data = seed;
        c.sig = sigOf(s);
        if (seed.words_pending) words(s.number, c, c.gen);
      } else load(s);
    }
    var parts = [];
    if (strip) parts.push(['strip', function () { return el('div', 'sl-strip'); }, strip]);
    var said = page().admin ? MM.title.words.copyOf(s.now || {}, page().now() || {}) : '';
    var note = MM.title.words.unlisted(s.now, page().now());
    if (!readable) {
      // Nothing is read of a season that has neither.
    } else if (!c.data) {
      parts.push(c.error
        ? ['failed', function () { return failed(s.number); }, function () {}]
        : ['wait', skeleton, function () {}]);
    } else {
      var list = rows(c.data);
      var run = folded(c, list);
      if (c.jumpTo != null) {
        var found = -1;
        list.forEach(function (r, i) { if (r.n === c.jumpTo) found = i; });
        if (found >= 0 && found < run) c.fold.open = true;
        if (found >= 0) c.range = Math.floor((found - (run && !c.fold.open ? run : 0)) / STEP);
        delete c.jumpTo;
      }
      var rest = run && !c.fold.open ? list.slice(run) : list;
      var gone = again(c.data);
      if (gone.length > 1) {
        parts.push(['lost', function () { return el('div', 'st st--lost', [el('p', 'st__said', null, { role: 'status' }), againButton()]); }, function (node) {
          kit().text(node.firstChild, MM.title.words.lost(gone.length));
          paintAgain(node.lastChild, s, gone, 'Get them again', 'Get the lost episodes of ' + s.name + ' again');
        }]);
      }
      if (said) parts.push(sayPart(said));
      if (note) parts.push(notePart(note));
      said = note = '';
      if (run) {
        parts.push(['fold', foldRow, function (node) {
          kit().text(node.firstChild, 'Episodes ' + list[0].n + ' to ' + list[run - 1].n);
          kit().attr(node, 'aria-expanded', String(c.fold.open));
          node.press = function () {
            c.fold.open = !c.fold.open;
            // Opened, it is read from its start.
            c.range = c.fold.open ? 0 : null;
            kit().redraw();
          };
        }]);
      }
      var part = range(c, rest);
      if (rest.length > PARTS_FROM) {
        parts.push(['range', function () { return el('div', 'ep-range', null, { role: 'group', 'aria-label': 'Which episodes' }); },
          function (node) { pills(node, c, rest, part); }]);
      }
      var from = rest.length > PARTS_FROM ? part * STEP : 0;
      var shown = rest.length > PARTS_FROM ? rest.slice(from, from + STEP) : rest;
      parts.push(['list', function () { return el('ul', 'watch-episodes'); }, function (node) {
        node.setAttribute('aria-label', s.name + ' episodes');
        kit().keyed(node, shown, function (r) { return (r.held ? 'h' : 'm') + r.n; }, function (r) {
          return r.held ? heldRow(r.held, s.number) : missingRow();
        }, function (li, r) {
          if (r.held) paintHeld(li, r.held, ((s.now || {}).away || []).indexOf(r.n) >= 0);
          else paintMissing(li, s, r.miss);
        });
      }]);
    }
    // Where no episodes stand, what is said of them stands all the same.
    if (said) parts.push(sayPart(said));
    if (note) parts.push(notePart(note));
    kit().keyed(panel, parts, function (p) { return p[0]; }, function (p) { return p[1](); }, function (node, p) { p[2](node); });
  }

  function sayPart(said) {
    return ['said', function () { return el('p', 'st__said', null, { role: 'status' }); }, function (p) { kit().text(p, said); }];
  }

  function notePart(note) {
    return ['note', function () { return el('p', 'st__said'); }, function (p) { kit().text(p, note); }];
  }

  /* ── The episodes watched before Next up ── */

  /* How many at the start of *list* fold into one row: an unbroken run of episodes here and
     watched, three or more, in the season with Next up. It is fixed when the season is shown, and
     only ends sooner where one of it is unmarked. */
  function folded(c, list) {
    function watched(i) { return i < list.length && !!list[i].held && !!list[i].held.watched; }
    var run = 0;
    if (c.fold === undefined) {
      var on = -1;
      list.forEach(function (r, i) { if (on < 0 && r.held && isNext(r.held)) on = i; });
      while (run < on && watched(run)) run++;
      c.fold = run >= 3 ? { count: run, open: false } : null;
    }
    if (!c.fold) return 0;
    for (run = 0; run < c.fold.count && watched(run);) run++;
    return run >= 3 ? run : 0;
  }

  function foldRow() {
    return pressable(el('button', 'ep-fold', [
      el('span'),
      el('span', 'sw sw--watched', [MM.dom.icon('i-check'), el('span', null, 'Watched')]),
      MM.dom.icon('i-chevron-down', 'ep-fold__chev')
    ], { type: 'button' }));
  }

  /* A season shown anew starts with its run folded, at the part that plays next. */
  function unfold(number) {
    var c = loaded[number];
    if (!c) return;
    delete c.fold;
    c.range = null;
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

  /* The season's own words, where they are not the show's. */
  function about(box, s) {
    var data = (loaded[s.number] || {}).data || {};
    var said = data.summary || s.summary || '';
    var summary = said !== page().data().overview ? said : '';
    if (box.getAttribute('data-season') !== String(s.number)) {
      box.textContent = '';
      box.className = 'sh__about';
      box.setAttribute('data-season', s.number);
    }
    var text = box.querySelector('.ttl-clamp');
    if (summary && !text) {
      text = box.appendChild(el('p', 'ttl-clamp', null, { id: 'sl-about-' + s.number }));
      box.appendChild(more(text, box, s.name));
    }
    box.hidden = !summary;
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

  /* *away*: it can't be played just now, so it leads nowhere. */
  function paintHeld(li, e, away) {
    var a = li.querySelector('.watch-ep');
    var next = !away && isNext(e);
    var begun = e.state === 'in_progress';
    var mark = li.querySelector('.mk-ep');
    // A mark on its way has already drawn what the row will be.
    var watched = mark && mark.getAttribute('aria-busy') === 'true' ? mark.getAttribute('aria-pressed') === 'true' : !!e.watched;
    if (mark) pressed(mark, e.watched);
    var sig = JSON.stringify([e.title, e.href, e.minutes, e.aired, e.state, e.minutes_left, e.progress_pct, e.summary, next, away, watched]);
    if (li.drawnAs === sig) return;
    li.drawnAs = sig;
    kit().attr(a, 'href', away ? null : core().safePath(e.href) || '#');
    a.classList.toggle('watch-ep--away', away);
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
    var label = next ? (begun ? 'Continue' : 'Next up') : begun && !away ? 'In progress' : '';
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
    if (away) title.appendChild(el('span', 'sr-only', ', can’t be played right now'));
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
    // One that has landed has nothing to switch, nor one that comes back only with its season.
    var on = !row || m.wanted === undefined || m.state === 'landed' || (s.now || {}).evicted ? null
      : wanted(m.number, s, m.wanted) && !stopping(s);
    li.setAttribute('data-episode', m.number);
    kit().text(li.querySelector('.ep-miss__n'), String(m.number));
    var title = li.querySelector('b');
    kit().text(title, m.title || 'No name yet');
    title.classList.toggle('is-un', !m.title);
    // Just switched off, by itself or with its season, it says so before the server does.
    // One that is here still says why it does not play.
    var state = on === false && !m.why && m.state !== 'later' ? 'stopped' : m.state;
    kit().text(li.querySelector('small'), MM.title.words.episode({ number: m.number, title: m.title, day: m.day, state: state, why: m.why }, s.now || {}, page().now()));
    var get = li.querySelector('.tl-get');
    if (again({ missing: [m] }).length) {
      paintAgain(get || li.appendChild(againButton()), s, [m.number], MM.title.words.again, 'Get episode ' + m.number + ' again');
    } else if (get) get.remove();
    var tog = li.querySelector('.tog');
    if (on === null) {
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

  /* Whether all of a season is fetched. Of one of which only some is, each episode's switch says which. */
  function isOn(number) {
    var row = cardRow(number);
    var now = ((page().now() || {}).seasons || []).filter(function (one) { return one.number === number; })[0] || {};
    return !!row && row.wanted && !now.stopped;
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
      if (cardRow(Number(key))) wanted(null, { number: Number(key) }, isOn(Number(key)));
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
    var name = episode === null ? s.name : 'Episode ' + episode;
    var mine = loaded;
    function post(what) {
      function ask() { return MM.api.post('/api/watch/manage/' + encodeURIComponent(ref) + '/wanted', what); }
      // Switching off stops the download, which an admin confirms.
      return what.wanted ? ask() : MM.reauth.run(ask, { what: 'stop getting this title' });
    }
    function undo() {
      if (mine !== loaded) {
        post(back);
        return;
      }
      send(s, episode, true, back);
      // The toast takes its Undo with it: the focus goes back to the switch, not to the title's top.
      kit().focus(s.number, episode === null ? '.sl-strip button' : '[data-episode="' + episode + '"] .tog');
    }
    kit().fail(s.number, '');
    // One press of this switch at a time.
    press.request = before ? before.then(function () { return post(body); }, function () { return post(body); }) : post(body);
    press.request.then(function () {
      if (!on) MM.title.go.since(ref, was).then(function (came) { MM.title.go.cancelled(name, came, undo); });
      if (mine !== loaded) return;
      press.sent = true;
      press.from = readFrom(s.number, episode);
      at(s.number).sig = null;
      page().refresh();
      kit().redraw();
    }, function (err) {
      if (mine !== loaded) return;
      if (fetching[key] === press) delete fetching[key];
      // Turning the dialog down is not a failure.
      kit().fail(s.number, err && err.error === 'reauth_cancelled' ? '' : MM.api.messageOf(err, 'Couldn’t change that. Try again.'));
    });
    kit().redraw();
  }

  /* Its copies are asked for by the episode that plays next, and what each of them has is read. */
  function languages(s, opener, byKey) {
    var held = (at(s.number).data || {}).episodes || [];
    var next = held.filter(function (e) { return !e.watched; })[0] || held[0];
    if (!next) return;
    MM.title.more.langs({
      key: next.key, title: page().data().title, episode: { number: next.number, title: next.title }, art: core().safePath(next.thumb_url) || undefined,
      season: { name: s.name, keys: held.map(function (e) { return e.key; }) }
    }, opener, byKey);
  }

  /* The dialogs say their own refusals and read the page again after a change. */
  function keep(s, opener) {
    var row = cardRow(s.number);
    if (row && row.id) window.MMWatch.admin.keepShow(row.id, page().data().title, null, s.number, opener);
  }

  /* Which opening of the title is on show. */
  function visit() { return page().visit ? page().visit() : null; }

  /* Season *number*'s Delete on its way, unless it was pressed before the title was left. */
  function removalOf(number) {
    var held = removing[number];
    return held && held.visit === visit() ? held : null;
  }

  function remove(s, opener) {
    var n = s.number;
    var row = cardRow(n);
    if (!row || !row.id || removalOf(n)) return; // its menu says it is asking, or deleting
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

  MM.title.episodes = { draw: draw, words: about, reset: reset, kept: function () { return loaded; }, stale: stale, show: show, unfold: unfold, stands: stands,
    data: function (n) { return loaded[n] && loaded[n].data || null; }, cardRow: cardRow, keep: keep, remove: remove, languages: languages,
    removing: function (n) { var held = removalOf(n); return held ? held.state : false; },
    fetch: function (s, on) { flip(s, null, on); }, sending: function (n) { return !!fetching[String(n)]; } };
})();
