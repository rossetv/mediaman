/* Watch: Ask AI. What the search panel knows of the AI (whether there is one, the person's
 * recent searches and phrases, how many answers they have left), what reads as a wish, their
 * questions, and a question's place on the page: the outlines that hold it, the wait, the
 * titles that answer it and the ways to narrow them.
 * A question belongs to the page, not to what shows it: it goes on while another is looked at
 * or the bar is closed, and is drawn where it is asked for again. One is asked at a time; a
 * newer one stops the one before. Nothing is built with innerHTML: every word comes from the
 * person, TMDB or a model.
 * On window.MMWatch.ask, which watch/search.js works. Needs watch/core.js; watch/search.js
 * when something is drawn.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;
  var el = core.el;
  var safePath = core.safePath;

  var URL = '/api/search/assist';
  var POLL_MS = 500;
  var SLOW_MS = 30000;
  var STOPPING_MS = 1500; // between tries while the call of a stopped question ends
  var STOPPING_TRIES = 60;
  var AI_MS = 180000; // the longest a question is waited for, its tries and polls together: covers the model's own timeout plus the answer check
  var LEAVING_MS = 8000; // how long a question waits at most for the server to be told of one given up
  var POLL_TRIES = 5; // polls in a row that may fail
  var KEPT = 30; // questions this page remembers
  var RECENT = 6;
  var HALF_TYPED_MS = 600000; // a search followed this soon by a longer one it begins was that one, as the server folds them
  var STORE = 'mm.watch.ask'; // of this tab: what was asked and the run begun last, with whose they are
  var LIKES = 20; // pages of titles like one it remembers
  var LONGEST = 200; // of a question, as the server takes it
  var LOW = 3; // answers left at which a wish waits for Return


  function tidy(text) { return String(text || '').replace(/\s+/g, ' ').trim().slice(0, LONGEST).trim(); }

  function wordCount(text) {
    return tidy(text).split(' ').filter(function (word) { return /[\p{L}\p{N}]/u.test(word); }).length;
  }

  /* ── What reads as a wish ── */

  // Always a wish, even over a title of the same words.
  var STRONG = /^(?:something|anything|shows?|films?|movies?|series|tv|documentar(?:y|ies)|anime)\s+(?:like|similar to)\b|\b(?:similar to|more like|close to|in the mood for|recommend|suggest|what (?:should|to|can)|to watch|i want|i'?m in the mood|for (?:kids|a date|date night|a rainy|tonight|a long|a short)|but (?:funnier|darker|shorter|lighter|scarier|sadder|newer|older|less|more|with|without|set))\b|\?\s*$/i;
  // A wish where no title has the words: a kind, a mood, a maker, a place or a time.
  var CUES = /\b(?:movies|films|shows|series|documentaries|docs|sitcoms|thrillers|comedies|dramas|westerns|musicals|originals|classics|miniseries|anime|horror|feel[- ]?good|funny|cosy|cozy|dark|underrated|mind[- ]?bending|slow[- ]?burn|netflix|hbo|apple tv|disney|pixar|a24|ghibli|marvel|bbc|nordic|korean|french|japanese|\d0s|(?:19|20)\d\d)\b/i;
  var JOINS = /\b(?:with|about|where|that|who|set in|without|not)\b/;
  // Ends in a word that waits for more: "shows like", "movies with".
  var TAIL = /\b(?:similar to|like|with|without|but|and|or|for|of|the|a|an|about|than|from|set in|in)\s*$/;

  function plainWords(text) { return tidy(text).toLowerCase().replace(/[^\p{L}\p{N}'\s]+/gu, ' ').replace(/\s+/g, ' ').trim(); }

  // A title's words as they are matched: no accents, apostrophes or leading "the".
  function titleWords(text) { return plainWords(text).normalize('NFD').replace(/[\p{M}']/gu, '').replace(/^the /, ''); }

  var YEARED = /^(.+) ((?:19|20)\d\d)$/;
  // Whether it may be a title and its year: not where the year follows a wish's "from" or "of".
  function yeared(text) {
    var found = YEARED.exec(titleWords(text));
    return !!found && !TAIL.test(found[1]) && !STRONG.test(tidy(text));
  }

  /* How *text*, a name with a year after it, names *title*: 2 by its whole name and year, 1 by its
     name before a subtitle and its year, else 0. */
  function ofYear(text, title) {
    var found = YEARED.exec(titleWords(text));
    if (!found || String(title.year) !== found[2]) return 0;
    var whole = titleWords(title.title);
    return whole === found[1] ? 2 : (titleWords(String(title.title).split(/: | [-–—] /)[0]) === found[1] ? 1 : 0);
  }

  /* Whether *text* is one of *titles*, those a search found: the whole of a name, its start, one
     followed by a number ("spy kids 2"), or one with its year ("dune 2021"). */
  function titled(text, titles) {
    var typed = titleWords(text);
    if (!typed) return false;
    var numbered = /^(.+) \d{1,4}$/.exec(typed);
    return (titles || []).some(function (title) {
      var whole = titleWords(title.title);
      return !!whole && (whole.indexOf(typed) === 0 || (!!numbered && numbered[1] === whole) || ofYear(text, title) > 0);
    });
  }

  /* Whether *text* reads as a wish for titles, and whether it is whole enough to ask. *exact*: it
     is a title the search found (see titled), so only a strong cue makes it a wish. */
  function intent(text, exact) {
    var n = plainWords(text);
    var words = n ? n.split(' ') : [];
    var wish = STRONG.test(tidy(text)) || (!exact && words.length >= 2 && CUES.test(n)) ||
      (!exact && words.length >= 6 && JOINS.test(n));
    wish = wish && words.length >= 2 && n.replace(/[\s']/g, '').length >= 6;
    return { wish: wish, ready: wish && !TAIL.test(n) };
  }

  /* ── What the panel knows ── */

  var state = null; // { account, available, tonight, tonightHidden, records, recent, phrases, left, auto, why }
  var loading = null;
  var wipes = 0; // times the searches were forgotten
  var pageLeft = false; // the page is being left for the next person's

  /* Ask the server again: what it knows changes, and so may who is signed in. */
  function load() {
    if (loading || pageLeft) return loading || Promise.resolve();
    var mine = wipes;
    loading = MM.api.get(URL).then(function (data) {
      if (mine !== wipes) return;
      var was = available();
      if (state && state.account !== data.account) { leavePage(); return; }
      state = {
        account: data.account || '',
        available: data.available === true,
        tonight: data.tonight === true,
        tonightHidden: data.tonight_hidden === true, // the person hid it, on any device
        records: data.records === true,
        recent: data.recent || [],
        phrases: data.personal && data.phrases ? data.phrases : [],
        // Answers left today: a number, or none known. Asking on its own is on unless switched off.
        left: typeof data.left === 'number' ? data.left : null,
        auto: data.auto !== false,
        resumes: data.resumes || null, // when new AI answers start again, while they are paused
        why: data.why || null, // why there is no AI, where there is none
        provider: data.provider || 'OpenAI'
      };
      if (available() !== was) sayAvailable();
    }).catch(function () { /* nothing of it is offered */ }).then(function () { loading = null; });
    return loading;
  }

  /* Someone else is signed in now: nothing of the person before is left on the page, in the
     bar, the address or the tab. */
  function leavePage() {
    if (pageLeft) return;
    pageLeft = true;
    keep(null);
    leave();
    items.clear();
    views.forEach(function (v) { v.hide(); });
    state = null;
    core.byId('watch-sheet').textContent = '';
    core.byId('watch-search').value = '';
    window.location.replace('/');
  }

  /* Send what is the person's own, with whose page this is: the server refuses it for another. */
  function send(method, path, body) {
    var opts = { headers: { 'X-Assist-Account': state ? state.account : '' } };
    return (method === 'delete' ? MM.api.delete(URL + path, opts) : MM.api.post(URL + path, body, opts)).catch(function (err) {
      if (err && err.error === 'other_account') leavePage();
      throw err;
    });
  }

  function sayAvailable() {
    document.dispatchEvent(new CustomEvent('mm:search-assist', { detail: { available: available() } }));
  }

  function available() { return !!state && state.available; }

  /* Whether *text* reads as a wish the AI is there to answer. */
  function fits(text, exact) { return available() && intent(text, exact).wish; }

  /* Whether the AI may be asked *text* at all, wish or not, when the person asks for it: a word is
     enough then. Asking on its own takes a wish, of two words or more. */
  function canAsk(text) { return available() && wordCount(text) >= 1; }

  /* What a reply says of the answers left today; with nothing said, a run begun has spent one. */
  function told(left, begun) {
    if (!state) return;
    if (typeof left === 'number') state = Object.assign({}, state, { left: left });
    else if (begun && state.left !== null) state = Object.assign({}, state, { left: Math.max(0, state.left - 1) });
  }

  /* Whether a wish is asked once the person pauses: they have not switched it off, and it leaves
     them a few answers of the day to ask for themselves. */
  function pausedUntil() { return available() && state.resumes ? state.resumes : ''; }
  function autoOk() { return available() && state.auto && !(state.left !== null && state.left <= LOW); }

  /* Whether *text* would be a wish, were the AI on. */
  function shaped(text, exact) { return !!state && intent(text, exact).wish; }

  /* Whether an admin is told, under a wish, what the AI needs: never switched off, which is no news
     on every question. */
  function failing() { return !available() && !!state && /^(no_key|refused|no_tmdb)$/.test(state.why || ''); }

  function same(a, b) { return tidy(a).toLowerCase() === tidy(b).toLowerCase(); }

  var searchedAt = {}; // when this page recorded each search, by its words in lower case

  /* Keep a search the person made, where their history is used. */
  function record(text) {
    var phrase = tidy(text);
    if (!state || !state.records || !phrase || (state.recent[0] && same(state.recent[0], phrase))) return;
    var mine = wipes;
    var at = Date.now();
    send('post', '/searches', { q: phrase }).then(function (data) {
      if (!data.recorded || mine !== wipes || !state) return;
      var key = phrase.toLowerCase();
      var rest = state.recent.filter(function (r) {
        var k = tidy(r).toLowerCase();
        return k !== key && !(key.indexOf(k) === 0 && at - (searchedAt[k] || -Infinity) <= HALF_TYPED_MS);
      });
      searchedAt[key] = at;
      state = Object.assign({}, state, { recent: [phrase].concat(rest).slice(0, RECENT) });
    }).catch(function () { /* the search itself is not held up by it */ });
  }

  /* Forget them, with the phrases and the answers made from them. */
  function forget() {
    return send('delete', '/searches').then(function () {
      wipes++;
      state = Object.assign({}, state, { recent: [], phrases: [] });
      keep(null);
      dropAll();
    });
  }

  /* What this tab remembers of the person who is signed in. */
  function kept() {
    try {
      var held = JSON.parse(window.sessionStorage.getItem(STORE)) || {};
      return state && state.account && held.who === state.account ? held : {};
    } catch (e) { return {}; }
  }

  function keep(what) {
    if (what && !(state && state.account)) return;
    try {
      if (what) window.sessionStorage.setItem(STORE, JSON.stringify(Object.assign({}, kept(), what, { who: state.account })));
      else window.sessionStorage.removeItem(STORE);
    } catch (e) { /* storage blocked */ }
  }

  function isKept() {
    try { return window.sessionStorage.getItem(STORE) !== null; } catch (e) { return false; }
  }

  /* The title whose like are on a page of their own: { ref, name, poster, asked }. */
  function keptLike(ref) {
    return (kept().likes || []).filter(function (l) { return l.ref === ref; })[0] || null;
  }

  function keepLike(like) {
    var rest = (kept().likes || []).filter(function (l) { return l.ref !== like.ref; });
    keep({ likes: [like].concat(rest).slice(0, LIKES) });
  }

  /* Forget every question and what came of it. */
  function dropAll() {
    leave();
    items.clear();
    views = views.filter(function (v) { return v.host.isConnected; });
    views.forEach(function (v) { if (v.item) v.show(question(v.item.kind, v.item.value, v.item.name)); });
  }

  // A page that Back brings is as it was left: things may have been cleared since, or the person changed.
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    if (items.size && !isKept()) dropAll();
    wipes++;
    loading = null;
    if (state) state = Object.assign({}, state, { recent: [], phrases: [] });
    load();
  });

  // Another tab may have signed someone else in.
  document.addEventListener('visibilitychange', function () { if (state && document.visibilityState === 'visible') load(); });
  window.addEventListener('focus', function () { if (state) load(); });

  /* ── Questions ── */

  var items = new Map(); // by key, the one asked last at the end
  var going = null; // the one being asked: { item, left, timer, posted, run }
  var leaving = Promise.resolve(); // the last one given up, till the server was told
  var views = [];

  /* The question of *kind* ("ask" or "like") about *value*: the words, or a title's ref. It is
     remembered from when it is asked. */
  function question(kind, value, name) {
    var key = kind + ':' + (kind === 'ask' ? tidy(value).toLowerCase() : value);
    var item = items.get(key) || {
      key: key, kind: kind, value: kind === 'ask' ? tidy(value) : value,
      state: 'new', // new, thinking, answer, nothing or refused
      chip: '', pressed: '', // the one the titles shown are narrowed by, and the one asked for
      narrowing: false, slow: false, waiting: false, note: '', refused: null,
      stage: '', // the step of its answer the server is at
      like: kind === 'ask' ? similarOf(value) : '', // what "similar to …" names
      top: null, // the title the search found under its words, named as the one the person likes
      heading: '', // the AI's few words for its answer
      halted: false, // stopped by the person: not asked again on its own
      thin: false, // a personal question while too little is known of the person
      tries: [], // other ways to ask it that may do better
      only: '', // the kind its titles are shown of, or '' for all
      stale: false, // what the person likes changed since it was answered
      base: null, shown: null, chips: [], instead: []
    };
    if (name) item.name = name;
    return item;
  }

  function remember(item) {
    items.delete(item.key);
    items.set(item.key, item);
    if (items.size > KEPT) items.delete(items.keys().next().value);
  }

  function changed(item) {
    views = views.filter(function (v) { return v.host.isConnected; });
    views.forEach(function (v) { if (v.item === item) v.draw(); });
  }

  /* Give up what is being asked. */
  function leave() {
    var g = going;
    if (!g) return;
    giveUp(g);
    rest(g.item);
    changed(g.item);
  }

  /* Stop asking *g*, and have the server end its run. */
  function giveUp(g) {
    going = null;
    g.left = true;
    clearTimeout(g.timer);
    clearTimeout(g.slow);
    clearTimeout(g.deadline);
    if (g.wake) g.wake();
    leaving = g.posted.then(function (run) { return run ? endRun(run) : null; });
  }

  /* No answer in time: the person is told so, with a way to ask again. */
  function expire(g) {
    if (going !== g) return;
    giveUp(g);
    refuse(g, null);
  }

  function endRun(run) {
    return MM.api.delete(URL + '/runs/' + run).catch(function () { /* it has ended, or does by itself */ });
  }

  /* Once *told* settles, or takes too long. */
  function inTime(told) {
    return new Promise(function (resolve) {
      var timer = setTimeout(resolve, LEAVING_MS);
      function go() {
        clearTimeout(timer);
        resolve();
      }
      told.then(go, go);
    });
  }

  /* Back to what it was before it was asked. */
  function rest(item) {
    item.narrowing = item.slow = item.waiting = false;
    item.pressed = item.chip;
    if (item.state === 'thinking') item.state = 'new';
  }

  /* The person stops it: it is not asked again until they ask. */
  function stop(item) {
    item.halted = true;
    if (going && going.item === item) leave();
  }

  /* Whether *item* is being asked. */
  function asking(item) { return !!going && going.item === item; }

  function pause(g, ms) {
    return new Promise(function (resolve) {
      g.wake = resolve;
      g.timer = setTimeout(resolve, ms);
    });
  }

  /* Ask it, or for it narrowed by *chip*, which is words of its own answer. *over* is the run
     of another tab whose place it takes; *auto*: the page asks it, as the person paused;
     *fresh*: other titles than its answer's, asked for by the person; *update*: asked anew
     over its answer, which stays till the new one comes. A question that names a title is
     asked once that title is found, with it. */
  function start(item, chip, over, auto, fresh, update) {
    chip = chip || '';
    remember(item);
    leave();
    var g = going = { item: item, chip: chip, auto: !!auto && !chip && !fresh, fresh: !!fresh, update: !!update && !chip && !fresh, left: false, timer: null, slow: null, deadline: null, wake: null };
    g.posted = inTime(leaving).then(function () {
      return over && !g.left ? inTime(endRun(over)) : null;
    }).then(function () { return item.like && !g.left ? lookSimilar(item) : null; })
      .then(function () { return post(g, STOPPING_TRIES); });
    item.halted = false;
    item.pressed = chip;
    item.note = '';
    item.refused = null;
    item.stage = '';
    // Other picks are looked for over the answer, which stays, dimmed, with its chips.
    if (chip || fresh || g.update) item.narrowing = true;
    else item.state = 'thinking';
    changed(item);
    g.slow = setTimeout(function () {
      item.slow = true;
      changed(item);
    }, SLOW_MS);
    g.deadline = setTimeout(function () { expire(g); }, AI_MS);
  }

  /* Returns the run to poll, or null: it was answered, refused or given up. */
  function post(g, tries) {
    if (g.left) return null;
    var item = g.item;
    var body = item.kind === 'like' ? { ref: item.value } : { q: item.value };
    var like = likeOf(item);
    if (like) body.like = like;
    if (g.auto) body.auto = true;
    if (g.chip) body.refine = g.chip;
    if (g.fresh) body.fresh = true;
    return send('post', '/' + item.kind, body).then(function (data) {
      told(data.left, data.status === 'running');
      if (data.status !== 'running') {
        if (!g.left) done(g, data);
        return null;
      }
      // Another page of this tab may find it going. Not over the newer one's.
      if (!going || going === g) keep({ run: data.run_id });
      if (!g.left) poll(g, data.run_id, POLL_TRIES);
      return data.run_id;
    }, function (err) {
      if (g.left) return null;
      var left = err && err.error === 'running' && err.data && err.data.run_id;
      if (left && left === kept().run) {
        keep({ run: 0 });
        return inTime(endRun(left)).then(function () { return post(g, tries); });
      }
      if (err && err.error === 'stopping' && tries > 0) {
        if (!item.waiting) {
          item.waiting = true;
          changed(item);
        }
        return pause(g, STOPPING_MS).then(function () { return post(g, tries - 1); });
      }
      refuse(g, err);
      return null;
    });
  }

  function poll(g, run, tries) {
    if (g.item.waiting) {
      g.item.waiting = false;
      changed(g.item);
    }
    g.timer = setTimeout(function () {
      MM.api.get(URL + '/runs/' + run).then(function (data) {
        if (g.left) return;
        told(data.left, false);
        if (data.status === 'done') done(g, data);
        else if (data.status === 'running') {
          var more = (data.owned || []).length + (data.others || []).length;
          // What is checked already shows, the rest outlined after it. A narrowing keeps the answer it narrows.
          if (!g.chip && !g.fresh && !g.update && more > titles(g.item).length) {
            g.item.shown = answerOf(data);
            g.item.stage = data.stage || g.item.stage;
            changed(g.item);
          } else if (data.stage && data.stage !== g.item.stage) {
            g.item.stage = data.stage;
            changed(g.item);
          }
          poll(g, run, POLL_TRIES);
        }
        else refuse(g, data.error === 'unavailable' || data.error === 'paused' ? { error: data.error, data: data } : null);
      }, function (err) {
        if (g.left) return;
        var gone = err && err.status >= 400 && err.status < 500 && err.status !== 429;
        if (gone || tries <= 1) refuse(g, err && (err.error === 'unavailable' || err.error === 'paused') ? err : null);
        else poll(g, run, tries - 1);
      });
    }, POLL_MS);
  }

  function ended(g) {
    clearTimeout(g.slow);
    clearTimeout(g.deadline);
    if (going === g) going = null;
    rest(g.item);
  }

  function done(g, data) {
    var item = g.item;
    ended(g);
    item.chip = item.pressed = g.chip;
    item.shown = answerOf(data);
    item.chips = data.chips || [];
    if (!g.chip) {
      item.base = item.shown;
      item.instead = data.instead || [];
      item.heading = tidy(data.heading);
      item.thin = data.thin === true;
      item.tries = triesOf(data.rewordings, item.value);
      item.stale = false;
    }
    item.state = g.chip || titles(item).length ? 'answer' : 'nothing';
    changed(item);
  }

  /* Whether other picks than the answer's are being looked for. */
  function renewing(item) { return !!going && going.item === item && going.fresh; }

  /* Whether it is being asked anew, over its answer, since what the person likes changed. */
  function updating(item) { return !!going && going.item === item && going.update; }

  /* Asked anew, once, for what the person likes now. */
  function update(item) {
    item.stale = false;
    start(item, '', null, false, false, true);
  }

  var tasteNews = false; // what the person likes changed, and the check-in they changed it in is still open

  /* Each answer drawn before tells the person it may be out of date. Nothing is asked by itself. */
  function tasteSeen() {
    tasteNews = false;
    items.forEach(function (item) {
      if (item.state !== 'answer' || item.stale) return;
      item.stale = true;
      changed(item);
    });
  }

  document.addEventListener('mm:taste-changed', function () {
    tasteNews = true;
    var checkin = window.MMTasteCheckin;
    if (!(checkin && checkin.isOpen())) tasteSeen();
  });
  document.addEventListener('mm:taste-seen', function () { if (tasteNews) tasteSeen(); });

  /* Narrow the answer by *chip*; by the one it is narrowed by already, back to all of it. */
  function narrow(item, chip) {
    if (item.pressed !== chip) { start(item, chip); return; }
    if (going && going.item === item) leave();
    item.chip = item.pressed = '';
    item.note = '';
    item.shown = item.base;
    changed(item);
  }

  /* ── Refusals, in words ── */

  function clock(at) { return at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }

  /* "after midnight", or the person's own time for the server's. */
  function resets(iso) {
    var at = new Date(iso || NaN);
    if (isNaN(at)) return '';
    if (at.getHours() + at.getMinutes() === 0) return ' after midnight';
    return ' after ' + clock(at) + (at.toDateString() === new Date().toDateString() ? '' : ' tomorrow');
  }

  /* What the person is told: { title, text, again }, *again* the button that asks once more.
     *kind*: only under a question is there a search. */
  function reason(err, kind) {
    var search = kind === 'ask' ? 'Search below works as always.' : 'Search works as always.';
    var code = err && err.error;
    var data = (err && err.data) || {};
    var limit = typeof data.limit === 'number' ? data.limit : null;
    if (code === 'unavailable' || ((code === 'limit' || code === 'limit_everyone') && limit === 0)) {
      return { off: true, why: code === 'unavailable' ? data.why || (state && state.why) : 'off', title: 'AI isn’t available right now', text: search };
    }
    if (code === 'paused') return { title: 'AI answers are paused until ' + (data.resumes || 'next month'), text: search };
    if (code === 'limit') {
      return {
        title: limit === null ? 'That’s today’s AI answers' : 'That’s today’s ' + limit + (limit === 1 ? ' AI answer' : ' AI answers'),
        text: 'They come back' + (resets(data.resets_at) || ' tomorrow') + '. ' + search
      };
    }
    if (code === 'limit_everyone') {
      return {
        title: 'AI is done for today on this server',
        text: 'The daily limit for everyone' + (limit === null ? '' : ', ' + limit + ',') + ' is reached. It starts again' +
          (resets(data.resets_at) || ' tomorrow') + '.'
      };
    }
    if (code === 'running') {
      return {
        title: 'Another question of yours is being answered', text: 'It was asked in another tab or on another device.',
        again: 'Stop it and ask this', run: data.run_id
      };
    }
    if (code === 'chatting') {
      return { title: 'AI is busy just now', text: 'It’s answering what you said in What you like. Ask again in a moment.', again: 'Try again' };
    }
    if (code === 'busy' || code === 'stopping') {
      return { title: 'AI is busy just now', text: 'Your question is still here. Try again in a moment.', again: 'Try again' };
    }
    if (code === 'too_many_requests') {
      return { title: 'That was a lot at once', text: 'Wait a minute, then ask again.', again: 'Try again' };
    }
    if (code === 'too_short') return { title: 'Ask with a few more words', text: 'Two or more say what you want.' };
    return { title: 'AI couldn’t answer just now', text: search, again: 'Try again' };
  }

  function refuse(g, err) {
    var item = g.item;
    var code = err && err.error;
    ended(g);
    // Asked on its own, and switched off on another device since, too few answers left, or another
    // tab's run or a word with mediaman going: it waits for Return, and says nothing of it.
    if (g.auto && /^(auto_off|auto_low|running|chatting|paused)$/.test(code || '')) {
      if (code === 'auto_off' && state) state = Object.assign({}, state, { auto: false });
      if (code === 'auto_low' && state && !(state.left !== null && state.left <= LOW)) state = Object.assign({}, state, { left: LOW });
      item.halted = true;
      changed(item);
      return;
    }
    if (code === 'limit' && state) state = Object.assign({}, state, { left: 0 });
    var why = reason(err, item.kind);
    if (why.off && state) {
      state = Object.assign({}, state, { available: false });
      sayAvailable();
    }
    if (g.update) item.stale = true;
    if (g.chip || g.fresh || g.update) {
      item.note = err && err.error === 'not_found' ? 'This answer is too old to narrow. Ask again for a new one.'
        : why.title + '. ' + why.text;
    } else {
      item.state = 'refused';
      item.refused = why;
    }
    changed(item);
  }

  function again(item) { start(item, '', item.refused && item.refused.run); }

  /* ── Pieces ── */

  function button(className, text) {
    var b = el('button', className, text);
    b.type = 'button';
    return b;
  }

  var dur = window.MM.dom.minutes;

  function orb(icon) {
    var node = el('span', 'ask__orb');
    node.setAttribute('aria-hidden', 'true');
    node.appendChild(icon ? MM.dom.icon(icon) : core.sparkle());
    return node;
  }

  /* "Because you like" the title a question names, with its poster. */
  function because(like) {
    var node = el('span', 'ask__because');
    var src = safePath(like.poster_url);
    var pic = node.appendChild(core.standIn(el('span', 'ask__because-pic'), like, src));
    pic.setAttribute('aria-hidden', 'true');
    if (src) {
      var img = pic.appendChild(el('img'));
      img.src = core.posterAt(src, 100);
      img.alt = '';
      img.setAttribute('data-broken-on-error', '');
    }
    node.appendChild(el('span', '', 'Because you like'));
    node.appendChild(el('b', '', like.title));
    return node;
  }

  /* ── The title a search names ── */

  var SIMILAR_URL = '/api/watch/similar?q=';
  // A bare "like …" is a title's own words as often as not ("Like Crazy"): it is searched for as it is.
  var SIMILAR_RE = /^(?:(?:(?:something|anything|shows?|films?|movies?|series|titles?)\s+)?(?:(?:similar|close)\s+to|more\s+like)|(?:something|anything|shows?|films?|movies?|series|titles?)\s+like)\s+(.+)$/i;
  var LOOKS = 20; // titles named that the page remembers
  var looks = new Map(); // by what was named: { state: loading or ok, title, ready }

  /* What "similar to …" or "more like …" names, or ''. */
  function similarOf(text) {
    var found = SIMILAR_RE.exec(tidy(text));
    return found && wordCount(found[1]) ? found[1] : '';
  }

  function looked(item) { return item.like ? looks.get(item.like.toLowerCase()) || null : null; }

  /* The title *item* names, once TMDB has told it, or the one its words are the name of:
     { ref, library_ref, title, kind, year, poster_url }. */
  function named(item) {
    var found = looked(item);
    return found && found.state === 'ok' ? found.title : item.top || null;
  }

  /* Find what *item* names, once for each name; one that failed is looked for again. Settles
     once it is known, found or not. */
  function lookSimilar(item) {
    var key = item.like && item.like.toLowerCase();
    if (!key) return Promise.resolve();
    if (looks.has(key)) return looks.get(key).ready;
    var found = { state: 'loading', title: null };
    looks.set(key, found);
    if (looks.size > LOOKS) looks.delete(looks.keys().next().value);
    found.ready = MM.api.get(SIMILAR_URL + encodeURIComponent(item.like)).then(function (data) {
      found.state = 'ok';
      found.title = data.title || null;
    }, function () {
      looks.delete(key);
    }).then(function () {
      views.forEach(function (v) { if (v.item && v.item.like && v.item.like.toLowerCase() === key) v.draw(); });
    });
    return found.ready;
  }

  /* The title named, as the server takes it: by its TMDB id. With none known, its question
     names it in words alone. */
  function likeOf(item) {
    var t = named(item);
    if (!t) return null;
    if (typeof t.tmdb_id === 'number' && t.tmdb_id > 0) return { tmdb_id: t.tmdb_id, kind: t.kind === 'movie' ? 'movie' : 'tv', title: t.title };
    var ref = /^tmdb-(movie|tv)-([0-9]{1,10})$/.exec(t.tmdb_ref || t.ref || '');
    return ref ? { tmdb_id: Number(ref[2]), kind: ref[1], title: t.title } : null;
  }

  /* ── The titles shown ── */

  var styleIds = 0;
  var WAITING = 10; // poster outlines that hold the answer's place: one row of them shows
  var STAGGER_MS = 35;
  var LONG_Q = 48; // a question longer than this is said again under the AI's heading for it
  var STAGES = { taste: 'Reading what you watch…', choosing: 'Choosing titles…', checking: 'Checking each one is real…' };

  function titles(item) { return item.shown ? item.shown.owned.concat(item.shown.others) : []; }

  /* An answer as the page keeps it: its titles, and the rows and top picks that name them by their
     place among owned then others. An answer from before it had rows has none. */
  function answerOf(data) {
    return {
      owned: data.owned || [], others: data.others || [], lead: data.lead,
      rows: Array.isArray(data.rows) ? data.rows : null,
      hero: Array.isArray(data.hero) ? data.hero : null
    };
  }

  var SORTS = ['movie', 'tv', 'anime'];
  var SORT_NAMES = { movie: 'Movies', tv: 'TV', anime: 'Anime' };

  /* Movies, TV or Anime: the answer's media_kind, or from the card's own movie or show. */
  function sortOf(t) {
    if (SORTS.indexOf(t.media_kind) > -1) return t.media_kind;
    return t.kind === 'movie' ? 'movie' : 'tv';
  }

  var TRIES = 3;
  var TRY_LONGEST = 60;

  /* The other ways to ask it: words, each once, never the question itself. */
  function triesOf(list, asked) {
    var seen = [tidy(asked).toLowerCase()];
    return (Array.isArray(list) ? list : []).map(function (text) {
      return typeof text === 'string' ? tidy(text).slice(0, TRY_LONGEST).trim() : '';
    }).filter(function (text) {
      var key = text.toLowerCase();
      if (!text || seen.indexOf(key) > -1) return false;
      seen.push(key);
      return true;
    }).slice(0, TRIES);
  }

  /* The answer as rows of a style each and the top picks over them, of the kind the person narrowed
     it to: { rows: [{ title, sub, fresh, cards }], hero: [cards] }. null for an answer with no rows
     to draw, which shows as one grid. Never the title the question names. */
  function styled(item) {
    var s = item.shown;
    if (!s || !s.rows || !s.rows.length) return null;
    var all = titles(item);
    var like = named(item);
    var only = kindShown(item);
    function at(i) {
      var t = typeof i === 'number' && i % 1 === 0 && i >= 0 && i < all.length ? all[i] : null;
      if (!t || (like && (t.ref === like.ref || (!!like.library_ref && t.library_ref === like.library_ref)))) return null;
      return !only || sortOf(t) === only ? t : null;
    }
    function cards(refs) {
      var out = [];
      (Array.isArray(refs) ? refs : []).forEach(function (i) {
        var t = at(i);
        if (t && out.indexOf(t) < 0) out.push(t);
      });
      return out;
    }
    var rows = s.rows.map(function (r) {
      r = r || {};
      return { title: tidy(r.title), sub: tidy(r.sub), fresh: r.fresh === true, cards: cards(r.refs) };
    }).filter(function (r) { return r.title && r.cards.length; });
    return rows.length ? { rows: rows, hero: cards(s.hero) } : null;
  }

  /* The kinds an answer with rows holds, in their order: chips to narrow it by come of them where
     it holds more than one. */
  function kindsOf(item) {
    var s = item.shown;
    if (!s || !s.rows || !s.rows.length) return [];
    var all = titles(item);
    return SORTS.filter(function (k) { return all.some(function (t) { return sortOf(t) === k; }); });
  }

  /* The kind the titles are shown of: none once the answer does not hold that and another. */
  function kindShown(item) {
    var kinds = kindsOf(item);
    return kinds.length > 1 && kinds.indexOf(item.only) > -1 ? item.only : '';
  }

  /* The titles shown, each once. */
  function shownCount(item) {
    var look = styled(item);
    if (!look) return picks(item).length;
    var seen = [];
    look.hero.concat.apply(look.hero, look.rows.map(function (r) { return r.cards; })).forEach(function (t) {
      if (seen.indexOf(t) < 0) seen.push(t);
    });
    return seen.length;
  }

  function refOf(t) { return (t.in_library && t.library_ref) || t.ref || ''; }

  // Of the library, or downloaded and on its way to it.
  function isHeld(t) { return window.MMWatch.search.isHeld(t); }

  /* The AI's picks, those ready to watch first, never the title the question names. */
  function picks(item) {
    var like = named(item);
    var all = titles(item).filter(function (t) {
      return !(like && (t.ref === like.ref || (!!like.library_ref && t.library_ref === like.library_ref)));
    });
    return all.filter(isHeld).concat(all.filter(function (t) { return !isHeld(t); }));
  }

  /* "8 titles": a download takes minutes, so what is held already is not counted apart. */
  function count(item) { return core.plural(shownCount(item), 'title'); }

  /* Marks *node* as the AI's pick, once, with why in its preview and its page. */
  function markPick(node, t) {
    if (node.classList.contains('is-ai-pick')) return;
    node.classList.add('is-ai-pick');
    var link = node.querySelector('.watch-card__link');
    if (t.reason) link.setAttribute('data-ai-why', t.reason);
    var title = node.querySelector('.watch-card__title');
    var spark = el('span', 'watch-card__spark');
    spark.setAttribute('aria-hidden', 'true');
    spark.appendChild(MM.dom.icon('i-sparkles'));
    title.insertBefore(spark, title.firstChild);
    title.after(el('span', 'sr-only', 'AI pick'));
  }

  /* A poster card as every row has, marked Ready where it is held. *bare*: why it was picked is in
     its preview alone, as in a row of cards. */
  function card(t, bare) {
    var search = window.MMWatch.search;
    var node = isHeld(t) ? search.heldCard(Object.assign({}, t, { ref: refOf(t) }), true) : search.tmdbCard(t);
    if (t.in_library && t.kind === 'show' && t.season_count) {
      core.caption(node.querySelector('.watch-card__sub'), 'TV · ' + core.plural(t.season_count, 'season'));
    }
    markPick(node, t);
    if (!bare) addWhy(node, t);
    return node;
  }

  /* The why goes under a card once, so a card drawn while checking keeps its place when the answer says why. */
  function addWhy(node, t) {
    if (!t.reason || node.querySelector('.watch-card__why')) return;
    var sub = node.querySelector('.watch-card__sub');
    if (sub) sub.after(whyLine(t.reason, t.reason_lead));
    else node.appendChild(whyLine(t.reason, t.reason_lead));
  }

  /* Why the AI picked it, under the card. The server names the "Because you liked …" it starts with,
     whole, since a title may hold a colon of its own. */
  function whyLine(text, lead) {
    var p = el('p', 'watch-card__why');
    if (lead && text.startsWith(lead + ':')) {
      p.appendChild(el('b', '', lead));
      p.appendChild(document.createTextNode(' · ' + text.slice(lead.length + 1).trim()));
    } else p.textContent = text;
    return p;
  }

  function outlineCard() {
    var node = el('div', 'watch-card watch-card--skel ask__skel');
    node.setAttribute('aria-hidden', 'true');
    node.appendChild(el('span', 'skel skel--poster'));
    // The card's sub-line, then its why: two lines, or three on a phone.
    for (var i = 0; i < 4; i++) node.appendChild(el('span', 'skel skel--line'));
    return node;
  }

  /* The one grid: the picks, and while the AI looks, outlines where the rest will land, so nothing
     on the page moves when they come. A card drawn already stays, and is only given its why. */
  function gridRows(item, phase) {
    var shown = phase === 'thinking' || phase === 'answer' ? picks(item) : [];
    var rows = shown.map(function (t) {
      return {
        key: refOf(t), sig: JSON.stringify(t), keepFocus: true,
        make: function () { return card(t); },
        update: function (node) { markPick(node, t); addWhy(node, t); }
      };
    });
    if (phase === 'thinking' || phase === 'new') {
      for (var i = rows.length; i < WAITING; i++) rows.push({ key: 'skel-' + i, make: outlineCard });
    }
    if (!rows.length && phase === 'answer' && item.chip) {
      rows = [{ key: 'none', sig: item.chip, make: function () { return el('p', 'ask__none', 'Nothing here fits “' + item.chip + '”'); } }];
    }
    return rows;
  }

  /* What the person is told where the AI is off: its *code* is the server's. An admin is told what to set. */
  function offWords(code, admin) {
    var name = (state && state.provider) || 'OpenAI';
    var claude = name === 'Claude';
    var card = ['Open the AI card', '/settings#intg-ai'];
    if (!admin) return { title: 'AI isn’t available right now', text: 'Search works as always.' };
    if (code === 'no_key') return { title: 'AI could answer this', text: 'Add ' + (claude ? 'a' : 'an') + ' ' + name + ' key in Settings and it will, right here.', link: card };
    if (code === 'refused') return { title: name + ' refused the key', text: 'Check it in the AI card.', link: card };
    // The search itself offers to set TMDB up, under its results.
    if (code === 'no_tmdb') return { title: 'AI needs TMDB', text: 'It checks every title it names against TMDB.' };
    if (code === 'off') return { title: 'AI in search is switched off', text: 'A daily limit is set to 0 in the AI card.', link: card };
    return { title: 'AI isn’t available right now', text: 'Search works as always.' };
  }

  document.addEventListener('mm:title-changed', function (e) {
    function now(t) {
      if (t.ref !== e.detail.ref) return t;
      return Object.assign({}, t, { download_state: e.detail.download_state, download_pct: e.detail.download_pct, download_says: e.detail.download_says });
    }
    items.forEach(function (item) {
      // Its rows and top picks stay the same lists, so they are not drawn again: their cards follow by themselves.
      function set(s) {
        if (!s || !s.others.some(function (t) { return t.ref === e.detail.ref; })) return s;
        return Object.assign({}, s, { others: s.others.map(now) });
      }
      var before = item.shown;
      var all = item.shown === item.base;
      item.base = set(item.base);
      item.shown = all ? item.base : set(item.shown);
      if (item.shown !== before) changed(item);
    });
  });

  /* ── The place of a question ── */

  /* *host*, which stands on the page, shows a question. *opts*: ask(text) asks another, plain(text)
     searches for it as it is, stopped(item), acted() when a chip is pressed, drawn(item) after each
     drawing, around(change) makes a change of height, and admin whether the person may change the
     settings. */
  function view(host, opts) {
    // Beside it: what is read out must not wait for what is busy.
    var status = el('p', 'sr-only');
    status.setAttribute('role', 'status');
    host.parentNode.insertBefore(status, host);
    var inside = host.appendChild(el('div', 'ask__in'));
    var v = { host: host, item: null, draw: draw, row: row, show: show, hide: hide };
    // An empty row of the chips' height: the answer's own chips take its place when they come.
    var held = el('div', 'refine is-held');
    held.setAttribute('aria-hidden', 'true');
    var drawn = null; // what *inside* holds: { item, phase, shape, part, grid, head, ... }
    views.push(v);

    /* *inside* holds *nodes*, with *part*, the titles, among them. What stays is not taken off the
       page: the cards in it are not drawn again. */
    function fill(item, phase, nodes, part, head) {
      var had = inside.contains(document.activeElement);
      nodes = nodes.filter(Boolean);
      if (part && (phase === 'thinking' || phase === 'new')) nodes.splice(1, 0, held);
      core.toArray(inside.children).forEach(function (node) { if (nodes.indexOf(node) < 0) node.remove(); });
      nodes.forEach(function (node, i) {
        var at = inside.children[i] || null;
        if (at !== node) inside.insertBefore(node, at);
      });
      if (part) part.node.removeAttribute('aria-hidden');
      host.hidden = !nodes.length;
      drawn = nodes.length ? { item: item, phase: phase, shape: shapeOf(item), part: part || null, grid: part ? part.grid : null, head: head || null } : null;
      host.classList.toggle('is-thinking', phase === 'thinking');
      host.classList.toggle('is-waiting', phase === 'new' && !!part);
      host.classList.remove('is-refining');
      host.setAttribute('aria-busy', phase === 'thinking' ? 'true' : 'false');
      if (had && nodes.length && !inside.contains(document.activeElement)) nodes[0].focus({ preventScroll: true });
    }

    function say(text) { if (status.textContent !== text) status.textContent = text; }

    function hide() {
      v.item = null;
      say('');
      if (drawn) opts.around(function () { fill(null, '', []); });
      if (opts.drawn) opts.drawn(null);
    }

    function show(item) {
      if (views.indexOf(v) < 0) views.push(v);
      v.item = item;
      draw();
    }

    /* The question of *text*; *exact*: it is a title the search found. */
    function row(text, exact) {
      var item = question('ask', text);
      item.exact = !!exact;
      show(item);
    }

    /* What a question not asked yet shows: the place its answer will take, a line where the AI
       cannot answer, or nothing. */
    function mode(item) {
      if (item.state !== 'new') return '';
      if (!available()) return item.kind === 'ask' && opts.admin && failing() && shaped(item.value, item.exact) ? 'off' : 'none';
      if (item.kind === 'ask' && !fits(item.value, item.exact)) return 'none';
      return state.left === 0 ? 'spent' : 'waiting';
    }

    /* What is drawn the same way: a change of it is drawn anew. */
    function shapeOf(item) {
      var like = named(item);
      return [item.state, like ? like.ref : '', mode(item)].join('|');
    }

    function draw() {
      var item = v.item;
      if (!item) return;
      var phase = item.state;
      var here = drawn && drawn.item === item && drawn.shape === shapeOf(item) ? drawn : null;
      if (here && phase === 'new') { drawHead(item); }
      else if (here && phase === 'answer') redraw(item);
      else if (here && phase === 'thinking') wait(item);
      else {
        opts.around(function () {
          if (phase === 'new') waiting(item);
          else if (phase === 'thinking') thinking(item);
          else if (phase === 'answer') answer(item);
          else if (phase === 'nothing') nothing(item);
          else refused(item);
        });
      }
      if (opts.drawn) opts.drawn(item);
    }

    /* ── Its heading, which stays from the wait to the answer ── */

    function headFor(item) {
      if (drawn && drawn.item === item && drawn.head) return drawn.head;
      var node = el('div', 'ask__row');
      node.tabIndex = -1;
      node.appendChild(orb());
      var words = node.appendChild(el('div', 'ask__words'));
      return {
        node: node, words: words, end: null,
        kicker: words.appendChild(el('span', 'ask__kicker')),
        title: words.appendChild(el('h2', 'ask__title')),
        asked: words.appendChild(el('p', 'ask__asked')),
        line: words.appendChild(el('p', 'ask__line'))
      };
    }

    function titleOf(item, phase) {
      if (item.kind === 'like') return 'More like ' + item.name;
      if (phase === 'answer' && item.heading) return item.heading;
      var like = named(item);
      if (like && phase !== 'new') return (like.kind === 'movie' ? 'Films like ' : 'Shows like ') + like.title.split(':')[0];
      return phase === 'new' ? 'Ask AI: “' + item.value + '”' : '“' + item.value + '”';
    }

    function waitingLine(item) {
      var touch = core.coarsePointer();
      if (item.kind === 'like') return 'Titles like it, chosen for you';
      if (autoOk() && !item.halted) return touch ? 'Answers when you stop typing, or tap Search' : 'Answers when you stop typing, or press ↵';
      return touch ? 'Tap Search to ask AI' : 'Press ↵ to ask AI';
    }

    function lineOf(item, phase) {
      if (phase === 'new') return waitingLine(item);
      if (phase === 'thinking') return waitText(item);
      if (item.narrowing) return renewing(item) ? 'Finding other picks…' : updating(item) ? 'Updating your picks…' : 'Narrowing…';
      var left = !opts.admin && state && state.left !== null ? ' · ' + state.left + (state.left === 1 ? ' AI answer' : ' AI answers') + ' left today' : '';
      return count(item) + left;
    }

    var KICKERS = { new: 'AI', thinking: 'AI is looking', answer: 'AI picks' };

    /* The heading of *item* as its phase has it; *end*: what stands at its end. */
    function drawHead(item, end) {
      var phase = item.state;
      var h = headFor(item);
      h.kicker.textContent = KICKERS[phase] || 'AI';
      h.title.textContent = titleOf(item, phase);
      var asked = phase === 'answer' && item.kind === 'ask' && item.heading && item.value.length > LONG_Q ? '“' + item.value + '”' : '';
      // While it looks, the line the answer will name the question on keeps its room.
      var holds = phase !== 'answer' && item.kind === 'ask' && item.value.length > LONG_Q;
      h.asked.textContent = asked;
      h.asked.hidden = !asked && !holds;
      h.asked.classList.toggle('is-held', !asked && holds);
      setLine(h, lineOf(item, phase));
      var like = named(item);
      if (like && !h.words.querySelector('.ask__because')) h.words.appendChild(because(like));
      // What stands at its end: Stop, or nothing.
      if (end !== undefined && end !== h.end) {
        if (h.end) h.end.remove();
        h.end = end;
        if (end) h.node.appendChild(end);
      }
      host.classList.toggle('is-refining', phase === 'answer' && item.narrowing);
      return h;
    }

    /* The line under the heading; a new step takes the place of the one before. */
    function setLine(h, text) {
      if (h.line.textContent === text) return;
      if (!h.line.textContent) { h.line.textContent = text; return; }
      var next = el('p', 'ask__line ask__step', text);
      h.line.replaceWith(next);
      h.line = next;
    }

    /* The titles: the top picks and a row for each style, or one grid. Of the same question it is
       the one already drawn, cards and all. */
    function body(item) {
      if (drawn && drawn.item === item && drawn.part) return drawn.part;
      var node = el('div', 'ask__body');
      var hero = node.appendChild(el('div', 'ask__hero'));
      // The cards of the rows are the answer's, as the grid's are, for the keys that go through them.
      var rows = node.appendChild(el('div', 'ask__grid ask__rows'));
      var grid = node.appendChild(el('div', 'watch-grid ask__grid'));
      return { node: node, grid: grid, hero: hero, rows: rows, look: null };
    }

    function drawGrid(item) {
      if (!drawn || !drawn.grid) return;
      var look = drawn.phase === 'answer' ? styled(item) : null;
      drawStyles(item, look);
      var grid = drawn.grid;
      var was = grid.offsetHeight;
      window.MMWatch.search.glide(grid, look ? [] : gridRows(item, drawn.phase), null, STAGGER_MS);
      // The outlines left over go as the grid draws in to its height, so what is under it eases up.
      var now = grid.offsetHeight;
      if (now < was && grid.animate && !core.reduceMotion()) {
        grid.animate([{ height: was + 'px' }, { height: now + 'px' }], { duration: 300, easing: core.token('--ease-out', 'ease-out') });
      }
    }

    /* One quiet line where the answer would be: why there is none, and the way on. */
    function quiet(item, phase, words, icon, after) {
      var node = el('div', 'ask__off');
      node.appendChild(orb(icon));
      var said = node.appendChild(el('div', 'ask__off-words'));
      said.appendChild(el('b', '', words.title));
      said.appendChild(el('span', '', words.text));
      if (words.link) {
        var a = node.appendChild(el('a', 'ask__link', words.link[0]));
        a.href = words.link[1];
      }
      (after || []).forEach(function (b) { if (b) node.appendChild(b); });
      fill(item, phase, [node]);
      say(words.title + '. ' + words.text);
    }

    function waiting(item) {
      var m = mode(item);
      if (m === 'none') { fill(item, 'new', []); say(''); return; }
      if (m === 'off') { quiet(item, 'new', offWords(state && state.why, opts.admin)); return; }
      if (m === 'spent') { quiet(item, 'new', reason({ error: 'limit', data: {} }, item.kind)); return; }
      var ask = null;
      if (item.kind === 'like') {
        ask = button('chip chip--again', 'Ask AI');
        ask.insertBefore(MM.dom.icon('i-sparkles'), ask.firstChild);
        ask.addEventListener('click', function () { start(v.item); });
      }
      var h = drawHead(item, ask);
      var part = body(item);
      fill(item, 'new', [h.node, part.node], part, h);
      part.node.setAttribute('aria-hidden', 'true');
      drawGrid(item);
      say('');
    }

    function waitText(item) {
      if (item.waiting) return 'Finishing your last question first…';
      var stage = item.stage || 'taste';
      var text = stage === 'taste' && !(state && state.records) ? 'Reading your question…' : STAGES[stage] || STAGES.taste;
      return item.slow ? 'This one is taking longer than usual.' : text;
    }

    /* The step it is at, in place of the one before. */
    function wait(item) {
      drawHead(item);
      say(waitText(item));
      if (drawn.part && titles(item).length) drawn.part.node.removeAttribute('aria-hidden');
      drawGrid(item);
    }

    function thinking(item) {
      var b = button('txt ask__stop', 'Stop');
      b.addEventListener('click', function () {
        stop(item);
        opts.stopped(item);
      });
      var h = drawHead(item, b);
      var part = body(item);
      fill(item, 'thinking', [h.node, part.node], part, h);
      if (!titles(item).length) part.node.setAttribute('aria-hidden', 'true');
      drawGrid(item);
      say(waitText(item));
    }

    /* The top picks and the rows of *look*, drawn anew only for another answer or kind. */
    function drawStyles(item, look) {
      var part = drawn.part;
      var key = look ? [item.shown.rows, item.shown.hero, kindShown(item)] : null;
      var had = part.look;
      if (key && had && key.every(function (k, i) { return k === had[i]; })) return;
      if (!key && !had) return;
      part.look = key;
      var spot = window.MMWatch.spotlight;
      if (spot) spot.stop(part.hero);
      part.hero.textContent = '';
      part.rows.textContent = '';
      if (!look) return;
      var hero = spot && look.hero.length ? spot.node(look.hero.map(spotOf), { act: play }) : null;
      if (hero) part.hero.appendChild(hero);
      look.rows.forEach(function (r) { part.rows.appendChild(styleRow(r)); });
      var rows = window.MMWatch.rows;
      if (rows) core.toArray(part.rows.querySelectorAll('.watch-row__viewport')).forEach(rows.init);
    }

    /* A title of the top picks, as the spotlight takes it. */
    function spotOf(t) { return Object.assign({}, t, { pick_ref: refOf(t) }); }

    /* Play, for a title the library holds: a film plays at once, a show opens on its page. */
    function play(t, title) {
      if (!t.in_library) return null;
      var href = safePath(t.play_href);
      var b = el(href ? 'a' : 'button', 'btn btn--lg btn--primary rec-spot__get');
      if (href) b.href = href;
      else {
        b.type = 'button';
        b.addEventListener('click', function () { title.click(); });
      }
      // One face, as the spotlight's own buttons have, so its icon sits beside the word.
      var face = b.appendChild(el('span', 'rec-spot__face'));
      face.appendChild(MM.dom.icon('i-play'));
      face.appendChild(el('span', '', 'Play'));
      b.setAttribute('aria-label', 'Play ' + t.title);
      return b;
    }

    /* A row of one style: its name, what of the person's it is like, and its titles. The one
       outside what they usually watch says so. */
    function styleRow(r) {
      var section = el('section', 'watch-row ask__style' + (r.fresh ? ' is-fresh' : ''));
      var head = section.appendChild(el('div', 'watch-row__head'));
      var title = head.appendChild(el('h3', 'watch-row__title', r.title));
      title.id = 'ask-style-' + (++styleIds);
      section.setAttribute('aria-labelledby', title.id);
      var sub = r.sub || (r.fresh ? 'Outside what you watch, and it might land' : '');
      if (sub) {
        var line = section.appendChild(el('p', 'ask__style-sub'));
        if (r.fresh) line.appendChild(el('span', 'ask__usual', 'Not your usual'));
        if (sub) line.appendChild(el('span', '', sub));
      }
      var viewport = section.appendChild(el('div', 'watch-row__viewport'));
      var scroller = viewport.appendChild(el('div', 'watch-row__scroll'));
      scroller.tabIndex = 0;
      scroller.setAttribute('role', 'region');
      scroller.setAttribute('aria-label', r.title);
      r.cards.forEach(function (t) { scroller.appendChild(card(t, true)); });
      return section;
    }

    /* What you like: the way to tell mediaman, from the answer. */
    function tasteButton() {
      if (!window.MMTaste) return null;
      var b = button('fpill ask__taste', '');
      b.appendChild(MM.dom.icon('i-sliders'));
      b.appendChild(el('span', '', 'What you like'));
      b.addEventListener('click', function () { window.MMTaste.openCheckin({ from: 'link', opener: b }); });
      return b;
    }

    function foot() {
      var node = el('p', 'ask__foot');
      node.appendChild(MM.dom.icon('i-sparkles'));
      node.appendChild(document.createTextNode('Chosen by AI from your question' + (state && state.records ? ' and what you watch' : '') + ', each checked to be real.'));
      return node;
    }

    function answer(item) {
      var h = drawHead(item, tasteButton());
      var part = body(item);
      var refine = el('div', 'refine');
      refine.setAttribute('role', 'group');
      refine.setAttribute('aria-label', 'Narrow it');
      var news = newsBar(item);
      var tries = el('div', 'ask__tries');
      tries.setAttribute('role', 'group');
      tries.setAttribute('aria-label', 'Try asking');
      var thin = thinLine();
      var note = el('p', 'ask__note');
      note.hidden = true;
      fill(item, 'answer', [h.node, refine, news, tries, thin, note, part.node, foot()], part, h);
      drawn.refine = refine;
      drawn.news = news;
      drawn.tries = tries;
      drawn.thin = thin;
      drawn.note = note;
      drawChips(item);
      drawMore(item);
      drawGrid(item);
      sayCount(item);
    }

    /* After what the person likes changed: their picks may be asked for again, once, by them. */
    function newsBar(item) {
      var node = el('div', 'ask__news');
      node.hidden = true;
      node.appendChild(orb());
      node.appendChild(el('span', 'ask__news-words', 'What you like changed'));
      var b = node.appendChild(button('chip ask__update', ''));
      b.appendChild(MM.dom.icon('i-rotate-right'));
      b.appendChild(el('span', '', 'Update picks'));
      b.addEventListener('click', function () {
        if (opts.acted) opts.acted(item);
        update(item);
      });
      return node;
    }

    function thinLine() {
      var node = el('div', 'ask__thin');
      node.hidden = true;
      node.appendChild(orb());
      var said = node.appendChild(el('div', 'ask__off-words'));
      said.appendChild(el('b', '', 'These fit your question, not yet you'));
      said.appendChild(el('span', '', 'Say what you like more or less of, and every answer follows it.'));
      return node;
    }

    /* The bar, the other ways to ask it and the line for someone new, as the answer has them. */
    function drawMore(item) {
      var news = drawn.news;
      var stale = item.stale && !item.narrowing;
      if (news.hidden === stale) {
        news.hidden = !stale;
        if (stale) say('What you like changed. Update picks asks for them again.');
      }
      drawn.thin.hidden = !item.thin;
      var tries = drawn.tries;
      if (drawn.triesOf !== item.tries) {
        drawn.triesOf = item.tries;
        tries.textContent = '';
        if (item.tries.length && opts.ask) {
          tries.appendChild(el('small', '', 'Try asking'));
          item.tries.forEach(function (text) {
            var b = tries.appendChild(chip(''));
            b.classList.add('ask__try');
            b.appendChild(MM.dom.icon('i-magnifying-glass'));
            b.appendChild(el('span', '', text));
            b.addEventListener('click', function () { opts.ask(text); });
          });
        }
      }
      tries.hidden = !tries.children.length;
    }

    function sayCount(item) {
      drawn.note.hidden = !item.note;
      drawn.note.textContent = item.note;
      say(item.note || lineOf(item, 'answer'));
    }

    function redraw(item) {
      drawHead(item);
      drawChips(item);
      drawMore(item);
      opts.around(function () {
        drawGrid(item);
        sayCount(item);
      }, [drawn.part.node.nextElementSibling]);
    }

    function chip(text) { return button('chip', text); }

    /* The ways to narrow it, and to ask for others, over the titles: by kind on the page itself,
       where the answer holds more than one, and by its own words through the AI. */
    function drawChips(item) {
      var refine = drawn.refine;
      var kinds = kindsOf(item);
      var sorts = kinds.length > 1 ? kinds.join() : '';
      if (drawn.chips !== item.chips || drawn.sorts !== sorts) {
        drawn.chips = item.chips;
        drawn.sorts = sorts;
        refine.textContent = '';
        refine.appendChild(el('small', '', 'Narrow it'));
        if (sorts) {
          kinds.forEach(function (k) {
            var b = chip(SORT_NAMES[k]);
            b.setAttribute('data-kind', k);
            b.addEventListener('click', function () {
              item.only = kindShown(item) === k ? '' : k;
              changed(item);
            });
            refine.appendChild(b);
          });
          refine.appendChild(el('span', 'refine__gap')).setAttribute('aria-hidden', 'true');
        }
        item.chips.forEach(function (text) {
          var b = chip(text);
          b.setAttribute('data-chip', text);
          b.addEventListener('click', function () {
            if (opts.acted) opts.acted(item);
            narrow(item, text);
          });
          refine.appendChild(b);
        });
        var other = refine.appendChild(chip('Different picks'));
        other.classList.add('chip--again');
        other.insertBefore(MM.dom.icon('i-rotate-right'), other.firstChild);
        other.addEventListener('click', function () {
          if (opts.acted) opts.acted(item);
          start(item, '', null, false, true);
        });
      }
      refine.firstChild.hidden = !item.chips.length && !sorts;
      var other = refine.querySelector('.chip--again');
      var busy = renewing(item);
      other.setAttribute('aria-pressed', String(busy));
      other.disabled = busy;
      var only = kindShown(item);
      core.toArray(refine.querySelectorAll('.chip[data-chip], .chip[data-kind]')).forEach(function (b) {
        var on = b.hasAttribute('data-kind') ? b.getAttribute('data-kind') === only : b.getAttribute('data-chip') === item.pressed;
        if (b.getAttribute('aria-pressed') === String(on)) return;
        b.setAttribute('aria-pressed', String(on));
        var tick = b.querySelector('.ico');
        if (tick) tick.remove();
        if (on) b.insertBefore(MM.dom.icon('i-check'), b.firstChild);
      });
    }

    /* The ways on from a question that came to nothing: its own, and a plain search for the title it named. */
    function ways(item, own) {
      var row = el('div', 'refine is-wrap ask__ways');
      (own || []).forEach(function (b) { row.appendChild(b); });
      if (item.like && opts.plain) {
        var b = row.appendChild(chip('Search for “' + item.like + '”'));
        b.insertBefore(MM.dom.icon('i-magnifying-glass'), b.firstChild);
        b.addEventListener('click', function () { opts.plain(item.like); });
      }
      return row.children.length ? row : null;
    }

    function nothing(item) {
      var told = item.kind === 'like' ? 'Nothing real is like “' + item.name + '”.' : 'Nothing real matches “' + item.value + '”.';
      var less = item.instead.map(function (text) {
        var b = chip(text);
        b.addEventListener('click', function () { opts.ask(text); });
        return b;
      });
      quiet(item, 'nothing', { title: 'No title fits all of that', text: told + (less.length ? ' Dropping one part may be enough:' : ' Nothing was made up to fill the gap.') });
      var more = ways(item, less);
      if (more) inside.appendChild(more);
    }

    function refused(item) {
      var why = item.refused;
      var off = why.off ? offWords(why.why, opts.admin) : why;
      var b = null;
      if (why.again) {
        b = chip(why.again);
        b.classList.add('chip--again');
        b.insertBefore(MM.dom.icon('i-rotate-right'), b.firstChild);
        b.addEventListener('click', function () { again(item); });
      }
      quiet(item, 'refused', off, why.again ? 'i-circle-exclamation' : null, [b]);
      var more = ways(item);
      if (more) inside.appendChild(more);
    }

    host.hidden = true;
    return v;
  }

  window.MMWatch.ask = {
    load: load,
    state: function () { return state; },
    available: available,
    intent: intent,
    titled: titled,
    yeared: yeared,
    ofYear: ofYear,
    fits: fits,
    canAsk: canAsk,
    autoOk: autoOk,
    pausedUntil: pausedUntil,
    shaped: shaped,
    record: record,
    forget: forget,
    kept: kept,
    keep: keep,
    keptLike: keptLike,
    keepLike: keepLike,
    question: question,
    start: start,
    stop: stop,
    asking: asking,
    view: view,
    similarOf: similarOf,
    lookSimilar: lookSimilar
  };
})();
