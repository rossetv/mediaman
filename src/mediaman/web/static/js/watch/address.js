/* Watch: the one owner of the page's address and of Back, on MMWatch.address.
 * The address says what is open. Each thing that opens because of it is a
 * layer, declared once:
 *
 *   MMWatch.address.layer({
 *     name, depth,     // a layer stands on those of lower depth
 *     params, hash,    // its keys of the query; true when the hash is its own
 *     read(here),      // its value (a string) from here.params, here.hash and
 *                      // here.entry, the layer the entry was pushed for; null: not open
 *     open(value, how), close(how),  // how: 'start', 'pop', 'push' or 'replace'
 *     under,           // true: opened by the address a page was loaded at, it gets
 *                      // an entry of the page without it under it, for Back to land on
 *     heading(value)   // optional: what the browser tab says while the layer is open
 *                      // on top, or null for the page's own title
 *     leave(to)        // asked before Back or Forward changes its value to *to*: true
 *                      // lets the step go; a Promise<boolean> holds it until it says
 *   });
 *
 * A link to the player takes the whole address along, so it can lead back here.
 *
 * push and replace move the address for a layer and do not call it back; every
 * other layer is brought into line. open and close may return true: the layer
 * places the page's scroll itself. close(name, done) calls *done* once the
 * close has run its course: made, or given up with the layer still open.
 * Whoever opens something asks still() first: a step still on its way would close it.
 * watch.js calls start() last.
 *
 * Needs watch/core.js.
 */
(function () {
  'use strict';

  var KEY = 'mm:watch:places';
  var KEPT = 50; // entries whose scroll outlives the page
  var LATE_MS = 1000; // a step through the history this late is not coming
  var LATER_MS = 3000; // and one given up on can still come for this long
  var GROW_MS = 3000; // how long a page, or a row, may go without growing on its way back to its scroll
  var ROWS_KEY = 'mm:watch:rows';
  var TITLES_KEY = 'mm:watch:titles';
  var HEADINGS = { grid: '.watch-all__title', explore: '.explore-title', search: '.results-top__title, .results-group__title' }; // of the layers that are views
  var HOLD_MS = 1000; // how long a page, or a row, stays where it was put before it is left there
  var MOST_MS = 5000; // how long the page is held at most, from when it last grew on its way
  var STILL_FRAMES = 3; // frames of standing still that are rest; the first can be the one it moved in
  var RUN_FRAMES = 3; // frames of moving the same way that are the person's
  var KEY_MS = 500; // focus this soon after a key was moved by it
  var TAKES = ['wheel', 'touchstart', 'pointerdown', 'mousedown', 'click', 'keydown']; // the person takes over

  var SITE = ' \u00B7 mediaman';
  var pageTitle = document.title; // what the tab says with nothing open
  var layers = []; // lowest first
  var values = {}; // what each open layer is open at, by name
  var started = false;
  var leaving = null; // the step asked of the browser and not yet made: { close, timer, then, land, done }
  var late = null; // the step given up on, should the browser make it after all: { by, id, until }
  var opening = null; // what waits for the steps to be over before it opens
  var undoing = false; // a step through the history being taken back while a layer is asked
  var letThrough = false; // the next step through the history was let go by its layer
  var places = {}; // each entry's scroll, by id
  var focused = {}; // the node each entry had the focus on, by id, while it is on the page
  var openedOn = {}; // the title opened from each entry, as its card had it, by id
  var ats = {}; // how far along each entry seen stands, by id
  var placing = null; // the scroll being put back
  var arriving = null; // the entry a step through the history leads to, while its layers open and close
  var rowsById = {}; // how far each entry's rows were scrolled when its page was left, by id
  var rowsNow = {}; // how far each row is scrolled, by its id

  /* ── Entries ── */

  /* This entry's own mark: its id, how many entries the page has pushed before
     it, the layer it was pushed for and, for each layer opened by a push, the
     number of the entry that did. */
  function mark() {
    var state = window.history.state;
    var m = state && state.mm;
    return m && typeof m.at === 'number' && Array.isArray(m.stack) ? m : null;
  }

  function newId() { return Math.random().toString(36).slice(2, 10); }

  function write(how, m, to) {
    window.history[how](Object.assign({}, how === 'replaceState' ? window.history.state : null, { mm: m }), '', shown(inner(to)));
  }

  /* The bar shows the address as its path: one opened at an old ?/# link, or a path whose name is not the title's. */
  function settle() {
    var l = window.location;
    var want = shown(currentUrl());
    if (l.pathname + l.search + l.hash !== want) window.history.replaceState(window.history.state, '', want);
  }

  /* An entry the page did not push: a fresh load, or a link followed in it. */
  function stamp() {
    if (!mark()) write('replaceState', { id: newId(), at: current ? ats[current] + 1 : 0, entry: null, stack: [] }, currentUrl());
    ats[mark().id] = mark().at;
  }

  /* ── Paths ──
     The layers read and write the page's address as it always was, the query and the hash of
     "/"; the bar shows it as a path: /show/severance-9530, /settings/users/3, /storage/evicted.
     The number at the end of a title's path decides; its name is only for people. */

  var H_KEYS = ['q', 'user', 'action', 'title', 'since', 'until', 'date', 'page', 'event']; // Activity's own
  var TITLE = /^#title=([^&]+)(?:&season=([0-9]{1,4}))?$/;
  // The places of the pane over Watch (watch/you.js), as the start of a path and what follows it.
  var PANE_PATH = /^\/(account|profile|settings|history|storage|downloads|tvs)((?:\/[A-Za-z0-9_:-]+){0,3})$/;
  var PANE_PLACE = /^(profile|settings|history|storage|downloads|tvs)(\/[A-Za-z0-9_:-]+){0,3}$/;
  var names = {}; // what each title's (and person's) path says before its number, by ref

  /* Lower case, accents dropped, every run of anything but a-z and 0-9 one "-", as the server's. */
  function slug(text) {
    return String(text || '').normalize('NFKD').replace(/\p{Mn}/gu, '').toLowerCase()
      .replace(/[^a-z0-9]+/g, '-').replace(/^-+/, '').slice(0, 60).replace(/-+$/, '');
  }

  function said(ref) {
    var n = names[ref];
    if (!n) return '';
    if (n.raw !== undefined) return n.raw;
    return [n.slug, n.kind === 'movie' && n.year ? n.year : ''].filter(Boolean).join('-');
  }

  /* What a title, or a person, is called, for its path; the bar follows if it shows it. */
  function name(ref, title, year, kind) {
    var n = names[ref] || {};
    var next = {
      slug: title ? slug(title) : n.raw !== undefined ? n.raw : n.slug || '',
      year: year ? String(year) : n.raw !== undefined ? '' : n.year || '',
      kind: kind === 'movie' ? kind : kind === 'show' || kind === 'tv' ? 'show' : n.kind
    };
    if (/^(movie|tmdb-movie)-/.test(ref)) next.kind = 'movie';
    names[ref] = next;
    if (!started) return;
    settle();
  }

  function titlePath(ref) {
    var m = /^(movie|show)-([0-9]{1,18})$|^tmdb-(movie|tv)-([0-9]{1,10})$|^(rec|pick)-([0-9]{1,10})$/.exec(ref);
    if (!m) return null;
    var kind = m[1] || (m[3] === 'tv' ? 'show' : m[3]) || (names[ref] && names[ref].kind) || 'movie';
    var rest = said(ref);
    return '/' + kind + '/' + (rest ? rest + '-' : '') + (m[2] || (m[4] ? 'tmdb' + m[4] : m[5] + m[6]));
  }

  /* The ref a title's path names, and what stands before its number. */
  function refOf(kind, segment) {
    var m = /^(?:(.*?)-)?(tmdb|rec|pick)?([0-9]{1,18})$/.exec(segment);
    if (!m || (m[2] && m[3].length > 10)) return null;
    var ref = !m[2] ? kind + '-' + m[3] : m[2] === 'tmdb' ? 'tmdb-' + (kind === 'show' ? 'tv' : 'movie') + '-' + m[3] : m[2] + '-' + m[3];
    if (!names[ref] || names[ref].raw !== undefined) names[ref] = { raw: m[1] || '', kind: kind };
    return ref;
  }

  /* The address a path stands for: "/" with the query and hash the layers read. */
  function plain(pathname, search, hash) {
    var query = new URLSearchParams(search);
    var own = []; // what the path says, first
    var m;
    var path = pathname.replace(/(.)\/+$/, '$1');
    if ((m = /^\/(movie|show)\/([^/]+)(?:\/season-([0-9]{1,4}))?$/.exec(path))) {
      var ref = refOf(m[1], m[2]);
      if (!ref) return null;
      hash = '#title=' + ref + (m[3] && m[1] === 'show' && /^show-/.test(ref) ? '&season=' + Number(m[3]) : '');
    } else if (path === '/storage/activity') {
      own.push(['you', 'history']);
    } else if ((m = PANE_PATH.exec(path))) {
      // A ?you= of its own says the place better than the path, as in an email's link.
      var place = query.get('you') || (m[1] === 'account' ? 'profile' : m[1]) + m[2];
      own.push(['you', place]);
      if (place.split('/')[0] === 'history') {
        var h = new URLSearchParams();
        if (query.has('h')) h = new URLSearchParams(query.get('h'));
        else H_KEYS.forEach(function (k) { query.getAll(k).forEach(function (v) { h.append(k, v); }); query.delete(k); });
        query.delete('h');
        if (h.toString()) own.push(['h', h.toString()]);
      }
    } else if ((m = /^\/genre\/([A-Za-z0-9-]{1,40})$/.exec(path))) {
      own.push(['genre', m[1].toLowerCase()]);
    } else if ((m = /^\/person\/([0-9]{1,18})(?:-([^/]*))?$/.exec(path))) {
      own.push(['person', m[1]]);
      if (!names['person-' + m[1]] || names['person-' + m[1]].raw !== undefined) names['person-' + m[1]] = { raw: m[2] || '' };
    } else if ((m = /^\/all\/([a-z_]{1,40})$/.exec(path))) {
      own.push(['all', m[1]]);
    } else if (path === '/library') {
      own.push(['all', 'library']);
    } else if (path !== '/search' && path !== '/') {
      return null;
    }
    // The old addresses of Downloads and of the disk, on Watch's own.
    if (path === '/' && query.get('dl') === '1') {
      query.delete('dl');
      if (!query.has('you')) own.push(['you', 'downloads']);
    }
    if ((m = /^#storage(?:-([a-z]+))?$/.exec(hash)) && !query.has('you')) {
      own.push(['you', 'storage' + (m[1] ? '/' + m[1] : '')]);
      hash = '';
    }
    own.forEach(function (kv) { query.delete(kv[0]); });
    var out = new URLSearchParams(own.map(function (kv) { return kv[0] + '=' + encodeURIComponent(kv[1]); }).join('&'));
    query.forEach(function (v, k) { out.append(k, v); });
    var text = out.toString();
    return '/' + (text ? '?' + text : '') + (hash || '');
  }

  /* A same-site address in its parts; one that starts with ? or # is *at*'s. Null for any other. */
  function parts(to, at) {
    to = String(to);
    var cut = to.indexOf('#');
    var hash = cut < 0 ? '' : to.slice(cut);
    var rest = cut < 0 ? to : to.slice(0, cut);
    cut = rest.indexOf('?');
    var search = cut < 0 ? '' : rest.slice(cut);
    var pathname = cut < 0 ? rest : rest.slice(0, cut);
    if (!pathname && at) {
      pathname = at.pathname;
      if (cut < 0) search = at.search;
    }
    if (!/^\/(?![\/\\])/.test(pathname)) return null;
    return { pathname: pathname, search: search === '?' ? '' : search, hash: hash === '#' ? '' : hash };
  }

  /* *to*, as the layers read it: a path of the page's own becomes "/" with its query and hash. */
  function inner(to) {
    var u = parts(to, here());
    if (!u) return to;
    return plain(u.pathname, u.search, u.hash) || u.pathname + u.search + u.hash;
  }

  /* *to* as the bar shows it: the part of it on top as its path, what is under it as before. */
  function shown(to) {
    var u = parts(to);
    if (!u || u.pathname !== '/') return to;
    var q = new URLSearchParams(u.search);
    var hash = u.hash;
    var path = '/';
    var m;
    var take = function (k) { var v = q.get(k); q.delete(k); return v; };
    var title = TITLE.exec(hash);
    var ref = null;
    if (title) {
      try { ref = decodeURIComponent(title[1]); } catch (e) { /* not a title */ }
    }
    if (ref && titlePath(ref)) {
      path = titlePath(ref) + (title[2] && /^show-/.test(ref) ? '/season-' + title[2] : '');
      hash = '';
    } else if (PANE_PLACE.test(q.get('you') || '')) {
      path = '/' + take('you');
      var h = take('h');
      if (path === '/history') {
        var clash = H_KEYS.some(function (k) { return q.has(k); });
        if (clash) q = new URLSearchParams('h=' + encodeURIComponent(h || '') + (q.toString() ? '&' + q : ''));
        else if (h) q = new URLSearchParams(h + (q.toString() ? '&' + q : ''));
      }
    } else if ((q.get('q') || '').trim()) {
      path = '/search';
    } else if (/^[a-z0-9-]{1,40}$/.test(q.get('genre') || '')) {
      path = '/genre/' + take('genre');
    } else if (/^[0-9]{1,18}$/.test(q.get('person') || '')) {
      var id = take('person');
      var who = said('person-' + id);
      path = '/person/' + id + (who ? '-' + who : '');
    } else if (/^[a-z_]{1,40}$/.test(q.get('all') || '')) {
      path = '/all/' + take('all');
    }
    var text = q.toString();
    return path + (text ? '?' + text : '') + hash;
  }

  function currentUrl() {
    var l = window.location;
    return plain(l.pathname, l.search, l.hash) || l.pathname + l.search + l.hash;
  }

  /* The address as the layers read it, in place of window.location. */
  function here() {
    var l = window.location;
    return parts(currentUrl()) || { pathname: l.pathname, search: l.search, hash: l.hash };
  }

  function url(params, hash) {
    var at = here();
    var query = new URLSearchParams(at.search);
    Object.keys(params || {}).forEach(function (key) {
      if (params[key] === null || params[key] === undefined) query.delete(key);
      else query.set(key, params[key]);
    });
    var text = query.toString();
    var tail = hash === undefined ? at.hash : hash ? '#' + hash : '';
    return at.pathname + (text ? '?' + text : '') + tail;
  }

  /* ── Layers ── */

  function named(name) {
    return layers.filter(function (l) { return l.name === name; })[0] || null;
  }

  function value(name) { return values[name] === undefined ? null : values[name]; }

  function readNow(l) {
    var at = here();
    var got = l.read({
      params: new URLSearchParams(at.search),
      hash: at.hash.replace(/^#/, ''),
      entry: (mark() || {}).entry || null
    });
    return got === null || got === undefined ? null : String(got);
  }

  /* One layer that fails must not keep the others from following the address. */
  function call(l, what, args) {
    try {
      return l[what].apply(l, args) === true;
    } catch (err) {
      setTimeout(function () { throw err; });
      return false;
    }
  }

  /* Bring every layer but *except* into line with the address: the ones that
     are gone close from the top down, then the rest open from the bottom up.
     Says whether one of them places the scroll. */
  function route(how, except) {
    var placed = false;
    layers.slice().reverse().forEach(function (l) {
      if (value(l.name) === null || readNow(l) !== null) return;
      values[l.name] = null;
      if (l.name !== except && call(l, 'close', [how])) placed = true;
    });
    layers.slice().forEach(function (l) {
      var now = readNow(l);
      if (now === null || now === value(l.name)) return;
      values[l.name] = now;
      if (l.name !== except && call(l, 'open', [now, how])) placed = true;
    });
    retitle();
    return placed;
  }

  function layer(def) {
    layers.push(def);
    layers.sort(function (a, b) { return a.depth - b.depth; });
    if (started) route('start', null);
  }

  /* The tab says what is open on top, as "<name> · Mediaman", else the page's own title. */
  function retitle() {
    var said = null;
    layers.slice().reverse().some(function (l) {
      if (value(l.name) === null || !l.heading) return false;
      try { said = l.heading(value(l.name)); } catch (err) { said = null; }
      return !!said;
    });
    document.title = said ? said + SITE : pageTitle;
  }

  function top() {
    var open = layers.filter(function (l) { return value(l.name) !== null; });
    return open.length ? open[open.length - 1].name : null;
  }

  /* ── Moving on ── */

  /* The layers of *stack* the address still opens. */
  function standing(stack) {
    return stack.filter(function (s) {
      var l = named(s.name);
      return l && readNow(l) !== null;
    });
  }

  function push(name, to) {
    to = inner(to);
    var was = mark();
    if (was && was.entry === name && name !== null && to === currentUrl()) return;
    // What opens over a preview takes its entry: the preview's own never stays behind it.
    var over = !!was && was.entry === 'preview' && name !== 'preview';
    if (over) values.preview = null;
    // A title's grows out of the card's preview, which closes itself then.
    var preview = window.MMWatch.preview;
    if (name !== 'title' && name !== 'preview' && preview && preview.close) preview.close();
    keepPlace();
    var ref = /#title=([a-z0-9-]+)$/.exec(to);
    // The title takes the preview's entry, so the page's own entry beneath it is the one that remembers.
    if (was && ref) openedOn[over && was.under ? was.under : was.id] = ref[1];
    var at = (was ? was.at : 0) + (over ? 0 : 1);
    // Nor does the sheet's of a title's page (js/title/sheet.js), which goes with the title.
    var sheet = !!(window.history.state || {}).mmSheet;
    var stack = was ? was.stack.filter(function (s) { return s.name !== 'preview'; }) : [];
    var open = stack.some(function (s) { return s.name === name; });
    if (sheet) window.history.replaceState(null, '', window.location.href);
    write(over || sheet ? 'replaceState' : 'pushState', {
      id: newId(), at: at, entry: name, under: name === 'preview' && was ? was.id : undefined,
      stack: name === null || open ? stack : stack.concat({ name: name, at: at })
    }, to);
    restack();
    stopPlacing();
    Object.keys(ats).forEach(function (id) {
      // Back and Forward no longer lead to it.
      if (ats[id] >= at) { delete ats[id]; delete places[id]; delete focused[id]; delete openedOn[id]; }
    });
    current = mark().id;
    ats[current] = at;
    places[current] = window.scrollY;
    if (started) route('push', name);
    letGo();
  }

  /* Drop from the entry's stack the layers its address no longer opens. Only
     when there are any: Safari refuses an address changed too often. */
  function restack() {
    var m = mark();
    var left = standing(m.stack);
    if (left.length !== m.stack.length) write('replaceState', Object.assign({}, m, { stack: left }), currentUrl());
  }

  function moveTo(to) {
    write('replaceState', mark(), to);
    restack();
  }

  function replace(name, to) {
    to = inner(to);
    stamp();
    moveTo(to);
    if (started) route('replace', name);
  }

  /* ── Back ── */

  /* Step *by* entries. *close*: a layer that must be shut at the end of it. A
     step the browser never makes (its history was lost) is done without it.
     *land* is called once the page stands where the step leads. */
  function step(by, close, land, done) {
    leaving = { close: close, then: null, land: land, done: done, timer: setTimeout(function () {
      if (!leaving) return;
      var asked = leaving;
      leaving = null;
      late = { by: by, id: (mark() || {}).id, until: Date.now() + LATER_MS };
      if (close) shut(close);
      if (asked.done) asked.done();
      // What waited on the step is dropped with it.
      if (asked.then) asked.then.dropped();
      openWaiting();
    }, LATE_MS) };
    window.history.go(by);
  }

  /* Run *fn* once the step under way is made, in place of what waited on it before. */
  function wait(fn, dropped) {
    if (leaving.then) leaving.then.dropped();
    leaving.then = fn;
    fn.dropped = dropped || function () {};
  }

  /* True: no step is under way, go on and open. Else false, and *fn* is called once
     the step is made or given up; the last one asked wins. */
  function still(fn) {
    if (!leaving) return true;
    opening = fn;
    return false;
  }

  function openWaiting() {
    var fn = opening;
    opening = null;
    // What the step was followed by may have started another.
    if (fn && still(fn)) fn();
  }

  /* The address without the layer's own part. */
  function without(l) {
    var params = {};
    (l.params || []).forEach(function (key) { params[key] = null; });
    return url(params, l.hash ? '' : undefined);
  }

  function shut(name) {
    if (value(name) === null) return;
    replace(null, without(named(name)));
    refocus();
  }

  function close(name, done) {
    done = done || function () {};
    var l = named(name);
    if (!l) return done();
    if (leaving) { wait(function () { close(name, done); }, done); return; }
    if (value(name) === null) return done();
    var m = mark();
    var stack = m ? m.stack : [];
    var own = stack.filter(function (s) { return s.name === name; })[0];
    var from = own ? own.at : stack.reduce(function (least, s) {
      return named(s.name).depth > l.depth ? Math.min(least, s.at) : least;
    }, Infinity);
    if (from === Infinity) {
      shut(name);
      done();
    } else step(from - 1 - m.at, name, null, done);
  }

  function back(name, land) {
    if (leaving) { wait(function () { back(name, land); }); return; }
    if (value(name) === null) return;
    var m = mark();
    if (m && m.entry === name) step(-1, null, land);
    else close(name);
  }

  var current = null; // the id of the entry the page stands at

  /* What a layer that may hold a step says of the one just made: a Promise, or null to go on. */
  function holder() {
    var open = layers.filter(function (l) { return l.leave && value(l.name) !== null; }).reverse();
    for (var i = 0; i < open.length; i++) {
      var to = readNow(open[i]);
      if (to === value(open[i].name)) continue;
      var said = open[i].leave(to);
      if (said && typeof said.then === 'function') return said;
    }
    return null;
  }

  function onPop() {
    if (undoing) {
      undoing = false;
      return;
    }
    var asked = leaving;
    leaving = null;
    if (asked) clearTimeout(asked.timer);
    var by = !asked && !letThrough && mark() && current && ats[current] !== undefined ? mark().at - ats[current] : 0;
    letThrough = false;
    // The step given up on, made late: what has been opened since stays.
    var missed = late;
    late = null;
    if (missed && by === missed.by && current !== missed.id && Date.now() < missed.until) {
      undoing = true;
      window.history.go(-by);
      return;
    }
    var holding = by ? holder() : null;
    if (holding) {
      undoing = true;
      window.history.go(-by);
      holding.then(function (go) {
        if (!go) return;
        letThrough = true;
        window.history.go(by);
      });
      return;
    }
    if (current) focused[current] = document.activeElement;
    stamp();
    current = mark().id;
    // What scrolls from here on is not the person.
    var saved = places[current];
    startPlacing();
    var shutting = asked && asked.close ? named(asked.close) : null;
    if (shutting && readNow(shutting) !== null) moveTo(without(shutting));
    arriving = { y: saved, rows: rowsNow };
    var placed = route('pop', null);
    arriving = null;
    settle();
    if (placed || saved === undefined) stopPlacing();
    else putBackTo(saved);
    refocus();
    if (asked && asked.land) asked.land();
    letGo();
    if (asked && asked.done) asked.done();
    if (asked && asked.then) asked.then();
    openWaiting();
  }

  /* ── Scroll and focus ── */

  function keepPlace() {
    var m = mark();
    if (!m) return;
    places[m.id] = window.scrollY;
    focused[m.id] = document.activeElement;
  }

  /* Until it stands where it should, what the page scrolls by is not kept. */
  function startPlacing() {
    stopPlacing();
    placing = { stop: [] };
  }

  function stopPlacing() {
    if (!placing) return;
    placing.stop.forEach(function (fn) { fn(); });
    placing = null;
    current = (mark() || {}).id || null;
  }

  /* Watch next's first titles are still on their way. */
  function filling() { return !!document.querySelector('#watch-next[data-filling]'); }

  /* Watches what stands at read(): once it has moved and come to rest, rest() is called; moving
     the same way frame after frame, it is the person, whatever they scroll with, and theirs(). */
  function follower(read, rest, theirs) {
    var at = read();
    var run = 0; // frames it moved the same way; back is negative
    var still = 0; // frames it stood still
    var busy = false;
    function frame() {
      var now = read();
      var by = now - at;
      at = now;
      still = by ? 0 : still + 1;
      if (still === STILL_FRAMES) {
        run = 0;
        busy = false;
        rest();
        return;
      }
      if (by) run = by > 0 ? Math.max(0, run) + 1 : Math.min(0, run) - 1;
      if (Math.abs(run) >= RUN_FRAMES) {
        busy = false;
        theirs();
        return;
      }
      window.requestAnimationFrame(frame);
    }
    return {
      moved: function () {
        if (busy) return;
        busy = true;
        still = 0;
        frame();
      },
      put: function () { at = read(); },
      busy: function () { return busy; }
    };
  }

  /* *fn* once in the next frame, however often it is asked for in this one. A resize observer's
     callback that reads the layout makes Safari lay out what its pass had not yet, and the sizes
     that moved are then reported as a loop: the read waits for the frame after. */
  function nextFrame(fn) {
    var queued = false;
    return function () {
      if (queued) return;
      queued = true;
      window.requestAnimationFrame(function () { queued = false; fn(); });
    };
  }

  /* Put the page back to where *target* says, and hold it there until what fills it has settled. */
  function putBack(target) {
    var mine = placing;
    var timer = null;
    var end = null;
    var furthest = 0; // where the page was too short to go on
    function there() { return Math.abs(window.scrollY - target()) < 2; }
    function go() {
      if (placing !== mine) return;
      wait();
      if (there()) return;
      window.scrollTo({ left: 0, top: target(), behavior: 'instant' });
      steps.put();
      if (!there() && window.scrollY > furthest) {
        furthest = window.scrollY;
        bound();
      }
    }
    // Safari moves a page that is put back while what fills it takes the place of its skeletons.
    function wait() {
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (filling()) wait();
        else stopPlacing();
      }, there() ? HOLD_MS : GROW_MS);
    }
    function bound() {
      clearTimeout(end);
      end = setTimeout(stopPlacing, MOST_MS);
    }
    function theirs() {
      if (placing !== mine) return;
      stopPlacing();
      onScroll();
    }
    function grown() { if (!steps.busy()) go(); }
    var steps = follower(function () { return window.scrollY; }, go, theirs);
    TAKES.forEach(function (type) {
      window.addEventListener(type, theirs, { passive: true, capture: true });
      mine.stop.push(function () { window.removeEventListener(type, theirs, { capture: true }); });
    });
    bound();
    mine.stop.push(function () { clearTimeout(timer); clearTimeout(end); });
    window.addEventListener('scroll', steps.moved, { passive: true });
    mine.stop.push(function () { window.removeEventListener('scroll', steps.moved); });
    // A page still filling is too short for it yet.
    if ('ResizeObserver' in window) {
      var grows = new ResizeObserver(nextFrame(grown));
      grows.observe(document.body);
      mine.stop.push(function () { grows.disconnect(); });
    }
    go();
  }

  function putBackTo(y) {
    // A layer may have moved on while it opened: *y* was the entry left.
    if (!placing) return;
    var anchor = document.documentElement.style;
    anchor.overflowAnchor = 'none';
    placing.stop.push(function () { anchor.overflowAnchor = ''; });
    putBack(function () { return y; });
  }

  /* What is in *slot* is about to be swapped: hold what the person sees. */
  function hold(slot) {
    if (placing || !started || window.scrollY === 0) return;
    var y = window.scrollY;
    var row = Array.prototype.filter.call(document.querySelectorAll('[data-row-id]'), function (n) {
      var r = n.getBoundingClientRect();
      return !slot.contains(n) && r.height > 0 && r.bottom > 0 && r.top < window.innerHeight;
    })[0];
    var top = row ? row.getBoundingClientRect().top : 0;
    startPlacing();
    putBack(function () { return row ? Math.max(0, window.scrollY + row.getBoundingClientRect().top - top) : y; });
  }

  function onScroll() {
    if (!placing && current) places[current] = window.scrollY;
  }

  /* ── The rows' scroll ── */

  var touched = {}; // the rows the person has scrolled, by id; Safari scrolls others by itself
  var keyAt = 0; // when a key was last pressed
  var finger = null; // where a touch began

  /* Whether *e* is the person scrolling *row* sideways, not the page past it. */
  function scrollsRow(e, row) {
    if (e.type === 'wheel') return e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY);
    if (e.type === 'touchmove') {
      var t = e.touches[0];
      return !!finger && Math.abs(t.clientX - finger.x) > Math.abs(t.clientY - finger.y);
    }
    if (e.type === 'mousedown') return e.target.classList.contains('watch-row__scroll');
    if (e.type === 'click') return !!e.target.closest('.watch-row__arrow') && row.contains(e.target);
    if (e.type === 'focusin') return Date.now() - keyAt < KEY_MS;
    return e.type === 'keydown';
  }

  var ROW_TAKES = ['wheel', 'touchmove', 'mousedown', 'click', 'keydown', 'focusin'];

  function onRowTaken(e) {
    if (e.type === 'keydown') keyAt = Date.now();
    var row = e.target && e.target.closest && e.target.closest('[data-row-id]');
    if (row && scrollsRow(e, row)) takeRow(row.getAttribute('data-row-id'));
  }

  /* The person is scrolling the row of *scroller* by what lies over it, such as a preview. */
  function rowTaken(scroller) {
    var row = scroller.closest('[data-row-id]');
    if (row) takeRow(row.getAttribute('data-row-id'));
  }

  function takeRow(id) {
    touched[id] = true;
    if (rowHolds[id]) rowHolds[id]();
  }

  function onRowScroll(e) {
    var row = e.target.closest && e.target.matches('.watch-row__scroll') && e.target.closest('[data-row-id]');
    var id = row && row.getAttribute('data-row-id');
    if (id && e.target.clientWidth && touched[id]) rowsNow[id] = e.target.scrollLeft;
  }

  var settled = {}; // the rows that stood still where they were put, by id
  var rowHolds = {}; // what ends each row's hold, by id

  /* Put each row in *root* back to where it was when this entry's page was left, or hold it at its start. */
  function putRowsBack(root) {
    if (!started) return;
    Array.prototype.forEach.call(root.querySelectorAll('[data-row-id] .watch-row__scroll'), function (scroller) {
      var id = scroller.closest('[data-row-id]').getAttribute('data-row-id');
      if (!touched[id] && !settled[id]) putRowBack(id, scroller);
    });
  }

  /* A row that is hidden has no scroll yet, and one still filling is too short for it. */
  function putRowBack(id, scroller) {
    var left = rowsNow[id] || 0;
    var timer = null;
    var watching = [];
    if (rowHolds[id]) rowHolds[id]();
    function done() {
      if (!watching) return;
      clearTimeout(timer);
      watching.forEach(function (o) { o.disconnect(); });
      watching = null;
      scroller.removeEventListener('scroll', steps.moved);
      delete rowHolds[id];
      scroller.style.scrollSnapType = '';
      if (touched[id]) rowsNow[id] = scroller.scrollLeft;
    }
    function there() { return Math.abs(scroller.scrollLeft - left) < 2; }
    function held() {
      if (there()) { settled[id] = true; done(); }
      else go();
    }
    function go() {
      if (!watching || !scroller.clientWidth) return;
      // A card given the focus with no key (a screen reader, voice control) is the person's, wherever this came from.
      if (focusedPast(scroller, left)) { takeRow(id); return; }
      scroller.style.scrollSnapType = 'none';
      if (!there()) {
        scroller.scrollTo({ left: left, behavior: 'instant' });
        steps.put();
      }
      clearTimeout(timer);
      // Safari may take a scroll back a frame later while the row fills.
      if (there()) timer = setTimeout(held, HOLD_MS);
      // Off the screen it loads nothing more, however long it takes to come there.
      else if (!scroller.parentNode.hasAttribute('data-row-more')) timer = setTimeout(done, GROW_MS);
    }
    var steps = follower(function () { return scroller.scrollLeft; }, go, function () { takeRow(id); });
    function grown() { if (!steps.busy()) go(); }
    rowHolds[id] = done;
    scroller.addEventListener('scroll', steps.moved, { passive: true });
    if ('ResizeObserver' in window) {
      watching.push(new ResizeObserver(nextFrame(grown)));
      watching[0].observe(scroller);
    }
    if ('MutationObserver' in window) {
      var grows = new MutationObserver(grown);
      grows.observe(scroller, { childList: true });
      watching.push(grows);
    }
    go();
  }

  /* Whether the focus is in *scroller* where less than half of it would show with the row at *left*. */
  function focusedPast(scroller, left) {
    var f = document.activeElement;
    if (!f || f === scroller || !scroller.contains(f)) return false;
    var r = f.getBoundingClientRect();
    var x = r.left - scroller.getBoundingClientRect().left + scroller.scrollLeft;
    var shown = Math.min(x + r.width, left + scroller.clientWidth) - Math.max(x, left);
    return shown < r.width / 2;
  }

  function seen(node) {
    return !!node && node !== document.body && document.body.contains(node) &&
      node.getClientRects().length > 0 && !node.closest('[inert]');
  }

  /* A node off the page takes no focus, and would keep all it stood in. */
  function letGo() {
    Object.keys(focused).forEach(function (id) {
      if (!document.body.contains(focused[id])) delete focused[id];
    });
  }

  function refocus() {
    if (seen(document.activeElement)) return;
    var node = focused[current];
    // A page that was loaded again has neither the node nor what opened its title.
    if (!seen(node)) node = cardOf(openedOn[current]) || firstSeen(HEADINGS[top()]);
    if (!node) return;
    window.MMWatch.core.drawTools(node);
    node.focus({ preventScroll: true });
  }

  function firstSeen(selector) {
    return !selector ? null : Array.prototype.filter.call(document.querySelectorAll(selector), seen)[0] || null;
  }

  function cardOf(ref) { return ref ? firstSeen('[data-title-ref="' + ref + '"]') : null; }

  /* A private window may refuse the storage; the page then opens at its top. */
  function remember() {
    if (current && !placing) places[current] = window.scrollY;
    var ids = Object.keys(places).slice(-KEPT);
    var kept = {};
    ids.forEach(function (id) { kept[id] = places[id]; });
    Object.keys(ats).forEach(function (id) { rowsById[id] = rowsNow; });
    var rows = {};
    Object.keys(rowsById).slice(-KEPT).forEach(function (id) { rows[id] = rowsById[id]; });
    var titles = {};
    Object.keys(openedOn).slice(-KEPT).forEach(function (id) { titles[id] = openedOn[id]; });
    try {
      window.sessionStorage.setItem(KEY, JSON.stringify(kept));
      window.sessionStorage.setItem(ROWS_KEY, JSON.stringify(rows));
      window.sessionStorage.setItem(TITLES_KEY, JSON.stringify(titles));
    } catch (e) { /* kept in memory only */ }
  }

  function recall() {
    try {
      var kept = JSON.parse(window.sessionStorage.getItem(KEY)) || {};
      Object.keys(kept).forEach(function (id) { if (typeof kept[id] === 'number') places[id] = kept[id]; });
      rowsById = JSON.parse(window.sessionStorage.getItem(ROWS_KEY)) || {};
      openedOn = JSON.parse(window.sessionStorage.getItem(TITLES_KEY)) || {};
    } catch (e) { /* nothing kept */ }
  }

  /* ── To the player ── */

  function onPlayLink(e) {
    var link = e.target.closest && e.target.closest('a');
    var to = link && link.getAttribute('href');
    if (!to || to.indexOf('/watch/play/') !== 0) return;
    var href = to.split('?');
    var query = new URLSearchParams(href[1]);
    var at = here();
    query.set('from', shown(at.pathname + at.search + (/^#title=/.test(at.hash) ? at.hash : '')));
    link.setAttribute('href', href[0] + '?' + query);
  }

  // Before the browser follows it, in this tab or in another.
  ['click', 'auxclick', 'contextmenu'].forEach(function (type) {
    document.addEventListener(type, onPlayLink, true);
  });

  /* A link to the page's own old address leads to its path. Its href stays as it is, as the
     code that opened it may still read it, and is put back once a new tab or a menu has it. */
  function pathOfLink(link) {
    var href = link && link.getAttribute('href');
    if (!href || !/^(\/(?![\/\\])|#title=)/.test(href) || link.hasAttribute('download')) return null;
    var to = inner(href);
    return (parts(to) || {}).pathname === '/' ? { to: to, bar: shown(to), href: href } : null;
  }

  function onAwayLink(e) {
    var link = e.target && e.target.closest && e.target.closest('a');
    var at = pathOfLink(link);
    if (!at || at.bar === at.href) return;
    link.setAttribute('href', at.bar);
    setTimeout(function () { if (link.getAttribute('href') === at.bar) link.setAttribute('href', at.href); });
  }

  document.addEventListener('auxclick', onAwayLink, true);
  document.addEventListener('contextmenu', onAwayLink, true);

  /* A plain click nothing on the page took: a title or a panel of this page opens over it as
     its hash once did, anything else loads at its path. */
  window.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || !started) return;
    var link = e.target && e.target.closest && e.target.closest('a');
    if (!link || (link.target && link.target !== '_self')) return;
    var at = pathOfLink(link);
    if (!at) return;
    var now = currentUrl();
    // The name at the top left leads home, to its top. Followed as it is from home, the page
    // loads again where the person was.
    var home = link.classList.contains('brand') && at.to === '/';
    if (home && now === '/' && top() === null) {
      e.preventDefault();
      window.scrollTo({ top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
    } else if ((at.to.split('#')[0] === now.split('#')[0] && at.to !== now) || (home && now === '/')) {
      e.preventDefault();
      window.history.pushState(null, '', at.bar);
      onPop();
      if (home) window.scrollTo({ top: 0, behavior: 'instant' });
    } else if (at.bar !== at.href) {
      e.preventDefault();
      window.location.assign(at.bar);
    }
  });

  /* ── Start ── */

  function start() {
    if (started) return;
    started = true;
    if ('scrollRestoration' in window.history) window.history.scrollRestoration = 'manual';
    recall();
    var fresh = !mark();
    stamp();
    current = mark().id;
    if (fresh) underneath();
    Object.assign(rowsNow, rowsById[current]);
    window.addEventListener('popstate', onPop);
    document.addEventListener('scroll', onRowScroll, { passive: true, capture: true });
    document.addEventListener('touchstart', function (e) {
      finger = { x: e.touches[0].clientX, y: e.touches[0].clientY };
    }, { passive: true, capture: true });
    ROW_TAKES.forEach(function (type) { document.addEventListener(type, onRowTaken, { passive: true, capture: true }); });
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('pagehide', remember);
    var saved = places[current];
    startPlacing();
    if (route('start', null) || saved === undefined) stopPlacing();
    else putBackTo(saved);
    settle();
    putRowsBack(document);
  }

  /* A page loaded with a layer that wants one gets the entry of the page without it, under its own. */
  function underneath() {
    var deep = layers.filter(function (l) { return l.under && readNow(l) !== null; })[0];
    if (!deep) return;
    var to = currentUrl();
    var m = mark();
    write('replaceState', m, without(deep));
    write('pushState', { id: newId(), at: m.at + 1, entry: deep.name, stack: [{ name: deep.name, at: m.at + 1 }] }, to);
    current = mark().id;
    ats[current] = m.at + 1;
  }

  window.MMWatch = window.MMWatch || {};
  window.MMWatch.address = {
    layer: layer,
    start: start,
    still: still,
    url: url,
    location: here,
    path: function (to) { return shown(inner(to)); },
    plain: inner,
    name: name,
    slug: slug,
    push: push,
    replace: replace,
    back: back,
    close: close,
    top: top,
    retitle: retitle,
    value: value,
    putRowsBack: putRowsBack,
    rowTaken: rowTaken,
    hold: hold,
    arriving: function () { return arriving; }
  };
})();
