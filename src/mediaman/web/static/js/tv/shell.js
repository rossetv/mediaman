/**
 * The TV app's shell: its screens, Back, the keys and the pointer, over tv.js.
 *
 * tv.js stays the page: it pairs, polls, resumes and plays. The app covers its idle screen alone
 * ("<TV> is ready"), and only once a "home" screen is added, while window.MMTV says the idle
 * screen is up; any other screen of tv.js (a code, a film, a wait) shows as it always has. A
 * browser below the floor leaves tv.js as it is; an app that throws MAX_ERRORS times within
 * ERROR_WINDOW_MS is put away, and the page loads itself anew once idle, a couple of times at most.
 *
 * For the other files of static/js/tv/:
 *   TV.screen.add(name, {draw(el, args), back(), key(action, e), leave(el), scroll(dir), shown(), alone, bare, beyond(dir)})
 *       draw fills the screen's element; back() and key() return true where they used the press.
 *       shown() tells a screen that it is on top again, as the one over it goes.
 *       alone: true keeps the focus off the top bar, whose tabs and avatar hide while it is up;
 *       bare: true hides them too but leaves Back, from which beyond(dir) says where a move
 *       sideways or down goes (focus.js).
 *       scroll(dir), where a screen has it, moves it a step up (-1) or down (1) without the focus, for
 *       a pointer resting at the top or foot, and returns false where it could not; elsewhere that
 *       moves the focus as Up or Down does.
 *   Pointer mode (html.tv-ptr) comes with a real move of a pointer and goes at the next arrow key:
 *       what the pointer is over takes the focus, a click is OK, Back shows above the first level,
 *       and a pointer resting on an element with an mmPage() (rows.js's arrows) calls it in turn.
 *   TV.screen.push(name, args), TV.screen.pop(), TV.screen.root(name, args), TV.screen.top()
 *       one history entry per level; pop() and the Back key go through history.back(), and only
 *       popstate moves, so a Back is never taken twice.
 *   TV.screen.ready(el): a screen whose content comes late says it has come, so that the focus
 *       kept through a reload lands on the very card or button it was on. A screen pushed with
 *       nothing to focus yet holds the focus off the top bar until then, so that OK pressed again
 *       as it loads is not Back; nor is an OK on what it then focuses, for OK_HOLD_MS.
 *   TV.screen.hold(): what the focus has just been moved to, by no press, takes no OK for OK_HOLD_MS.
 *   TV.screen.instead(gone, node): Back comes to `node` where it would have come to `gone`.
 *   TV.layer(el, {key}) and TV.close(then): a menu or panel over the screen, as a level of its own.
 *   TV.stopFirst(got, play): the question put before stopping someone else's film to play.
 *   TV.element(tag, className, text): a new element; an empty className or text is left out.
 *   TV.safe(fn): fn, its errors counted towards putting the app away.
 *   TV.leave() hands the TV back to tv.js's screens; TV.enter() brings the app back.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var element = TV.element = function (tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  var MAX_ERRORS = 3;
  var ERROR_WINDOW_MS = 60000;     // this many errors within this long put the app away
  var CRASHES = 'mm-tv-crashes';   // in session storage: the page's loads anew for that, {n, at}
  var CRASHES_MAX = 2;             // at most this many within CRASHES_MS: then the plain page stays
  var CRASHES_MS = 600000;
  var IDLE_POLL_MS = 1000;
  var KEPT_ROUTE = 'mm-tv-route';  // the screens open as the page reloads, used within RESTORE_MS
  var RESTORE_MS = 60000;
  var DUR_MS = 250;                // as long as tv-app.css's slowest move
  var FADE_MS = 100;               // as long as tv-app.css's fade of a screen going
  var WHEEL_MS = 150;              // one step per notch, so that a trackpad does not fly; under a remote's own pace in link mode
  var REST_MS = 400;               // the pointer rests this long on a row's arrow, or a screen's top or foot, before it scrolls
  var REPEAT_MS = 350;             // and scrolls on this often while it stays there
  var EDGE = 32;                   // stage pixels from the top or the foot where a resting pointer scrolls the screen
  // The tip was read on this TV, or the arrows used after a pointer: it comes no more. A new key, so
  // that a TV done with the tip's first words sees the corrected ones once.
  var TIP_DONE = 'mm-tv-tip';
  var TIP_MS = 20000;
  var TIP_SEEN_MS = 3000;          // a click goes through the tip's first moments without putting it away: it may not have been read
  var TOAST_MS = TV.TOAST_MS = 4000;
  var BACK_WAIT_MS = 1000;         // a browser that never answers history.back() with popstate
  var BACK_REPEAT_MS = 120;        // a Back this soon after another is a held key's repeat, where the TV does not say so
  var BACK_HELD_MS = 600;          // a Back this soon after another with no keyup between is held, past a TV's first repeat
  var BACK_TWICE_MS = 1000;        // a popstate of no Back of the app's this soon after a Back key is that key again
  var QUIET_MS = 30000;            // with no key for this long, and nothing open, a new version may load
  var OK_HOLD_MS = 300;            // an OK this soon on what a pushed screen gave the focus to is the press that opened it, twice
  var OK_BURST_MS = 400;           // an OK this soon after one the app took, once a film has the screen, is no press on the film
  var CHECK_MS = 20000;            // the page tells mediaman how its load went this long after it began

  var failures = [], broken = false, thrown = 0;

  function fail() {
    broken = true;
    show(false);
    // Keys and a pointer now go to tv.js's screens alone, and still hold the reload off.
    var stir = function () { stirredAt = Date.now(); };
    document.addEventListener('keydown', stir, true);
    document.addEventListener('mousemove', function (e) { if (!window.MMTV || window.MMTV.moved(e)) stir(); }, true);
    document.addEventListener('wheel', stir, true);
    document.addEventListener('mousewheel', stir, true);
  }
  /* The app is put away, and the page loads itself anew once nothing plays, no key has been pressed
     for a while and no phone is typing to it. A page that has done so twice lately stays as it is:
     tv.js alone. */
  function reloadWhenIdle() {
    setTimeout(function () {
      try {
        if (window.MMTV.mode() !== 'idle' || asked || Date.now() - stirredAt < QUIET_MS) { reloadWhenIdle(); return; }
        var kept = JSON.parse(sessionStorage.getItem(CRASHES) || 'null');
        var fresh = !(kept && Date.now() - kept.at < CRASHES_MS);
        if (!fresh && kept.n >= CRASHES_MAX) return;
        sessionStorage.setItem(CRASHES, JSON.stringify({ n: fresh ? 1 : kept.n + 1, at: fresh ? Date.now() : kept.at }));
        keepRoute();
        location.reload();
      } catch (e) { /* With no session storage there is no telling a loop: the plain page stays. */ }
    }, IDLE_POLL_MS);
  }
  TV.safe = function (fn) {
    return function () {
      if (broken) return undefined;
      try { return fn.apply(this, arguments); } catch (e) {
        var at = Date.now();
        thrown += 1;
        failures.push(at);
        while (at - failures[0] >= ERROR_WINDOW_MS) failures.shift();
        if (window.console && console.error) console.error(e);
        if (failures.length >= MAX_ERRORS) { fail(); reloadWhenIdle(); }
        return undefined;
      }
    };
  };

  TV.esc = window.MMTV && window.MMTV.esc;
  /* Several people as one: two are both named, more are counted. */
  TV.namesOf = function (list) { return list.length < 3 ? list.join(' and ') : list[0] + ' and ' + (list.length - 1) + '\u00a0others'; };

  /* ── the page's own check of its load, told to mediaman once ── */

  var began = Date.now(), marks = {};
  try { if (performance.timing.navigationStart) began = performance.timing.navigationStart; } catch (e) { /* From when this ran. */ }
  function since(at) { return Math.min(3600000, Math.max(0, Math.round(at - began))); }
  /* The first time the page got to `name`: 'poll', 'home'. */
  TV.mark = function (name) { if (!(name in marks)) marks[name] = since(Date.now()); };
  function tellLoad() {
    var px = function (n) { return Math.min(16384, Math.max(0, Math.round(n) || 0)); };
    var body = { viewport: [px(window.innerWidth), px(window.innerHeight)], dpr: Math.min(8, window.devicePixelRatio || 1), errors: Math.min(1000, thrown) };
    if (window.screen && window.screen.width) body.screen = [px(window.screen.width), px(window.screen.height)];
    try {
      var timing = performance.timing;
      if (timing.domContentLoadedEventEnd) body.dom_ms = since(timing.domContentLoadedEventEnd);
      if (timing.loadEventEnd) body.load_ms = since(timing.loadEventEnd);
    } catch (e) { /* A browser that keeps no timing. */ }
    if ('poll' in marks) body.poll_ms = marks.poll;
    if ('home' in marks) body.home_ms = marks.home;
    TV.api.post('check', body);
  }

  var root = document.documentElement;
  var app = document.getElementById('tva');
  var stage = document.getElementById('tva-stage');
  var shelf = document.getElementById('tva-screens');
  var bar = document.getElementById('tva-bar');
  var over = document.getElementById('tvx');
  var toastNode = document.getElementById('tvx-toast');

  /* What the app needs, which a TV from before it may lack: tv.js alone serves that TV. */
  function floor() {
    var probe = document.createElement('div');
    var stored = true;
    try { localStorage.getItem('mm-tv'); } catch (e) { stored = false; }
    return Boolean(stored && app && stage && shelf && bar && over && window.MMTV && window.JSON && probe.classList &&
      (window.requestAnimationFrame || window.webkitRequestAnimationFrame) && window.history && history.pushState &&
      probe.getBoundingClientRect && probe.querySelectorAll && window.addEventListener &&
      ('transform' in probe.style || 'webkitTransform' in probe.style));
  }

  /* ── showing the app over tv.js's idle screen ── */

  var on = false, started = false, loaded = false, left = false;

  function show(want) {
    if (want === on) return;
    on = want;
    if (want) { app.className = 'tva on'; root.classList.add('is-app'); }
    else { app.className = 'tva is-gone'; root.classList.remove('is-app'); }
    app.setAttribute('aria-hidden', want ? 'false' : 'true');
    if (!want) untip();
  }

  function check() {
    var want = loaded && !broken && !left && Boolean(screens.home) && window.MMTV.mode() === 'idle';
    if (want && !started) start();
    if (on && !want) unlayer();
    show(want && !broken);
  }

  /* Every menu and dialog goes at once, its buttons' work not done, as a film or another of tv.js's
     screens takes the TV: none waits over it, nor under the next Back as the app comes again.
     Their history entries stay, as Back counts presses and never entries. */
  function unlayer() {
    var first = null;
    while (levels.length && topLevel().layer) { first = topLevel(); drop(true); }
    if (!first) return;
    rescope();
    if (first.was) TV.focus.to(first.was);
    TV.focus.settle();
  }

  TV.leave = function () { left = true; check(); };
  TV.enter = function () { left = false; check(); };

  /* ── screens, layers and history ── */

  var screens = {};
  var levels = [];           // {name, args, def, el, was} for a screen, {layer, key, then, was} over one
  var backs = 0, backTimer = null, waiting = [];
  var backKeyAt = -Infinity;
  var keyUps = false, backDown = false;    // whether the TV sends Back's keyup; Back down with none since
  var took = { on: null, at: -Infinity };  // where and when the focus came onto a pushed screen's content

  function topLevel() { return levels[levels.length - 1]; }
  function topScreen() {
    for (var i = levels.length - 1; i >= 0; i--) if (!levels[i].layer) return levels[i];
    return null;
  }
  function entry() { history.pushState({ mm: levels.length }, ''); }

  /* `late`: the top bar says where the app is only once the screen going has faded. */
  function rescope(late) {
    var top = topLevel(), under = topScreen();
    // What a pointer rested on belongs to the level it was over.
    aim(null);
    if (Date.now() - tipAt >= TIP_SEEN_MS) untip();
    strip(Boolean(under && under.def.bare));
    // A screen `alone` keeps the focus off the top bar, whose tabs would leave it unanswered.
    TV.focus.scope(top.layer ? [top.layer] : under && under.def.alone ? [top.el] : [bar, top.el]);
    clearTimeout(barTimer);
    if (late) barTimer = setTimeout(TV.safe(lightBar), FADE_MS); else lightBar();
  }
  var barTimer = null;
  function lightBar() {
    var under = topScreen(), name = under ? under.name : '', count = 0;
    for (var i = 0; i < levels.length; i++) if (!levels[i].layer) count += 1;
    // A pointer is shown Back only where it goes back a level, not where it asks to leave.
    bar.className = 'tva-bar' + (count > 1 ? '' : ' is-root') + (under && under.def.alone ? ' is-alone' : '') + (under && under.def.bare ? ' is-bare' : '');
    tab('tva-home', name === 'home');
    tab('tva-search', name === 'search');
  }
  /* The tabs and the avatar out of the focus's reach on a bare screen, and back in it on any other. */
  function strip(bare) {
    var all = bar.querySelectorAll('.tva-tab, .tva-me');
    for (var i = 0; i < all.length; i++) if (bare) all[i].removeAttribute('data-f'); else all[i].setAttribute('data-f', '');
  }
  /* Where the focus comes into the top bar: the lit tab, or Home; Back only where it is all there is. */
  function entryTab() {
    var under = topScreen(), lit = bar.querySelector('.tva-tab.is-on');
    if (under && under.def.bare) return document.getElementById('tva-back');
    return lit && lit.getAttribute('hidden') === null ? lit : document.getElementById('tva-home');
  }
  function pastBar(dir) {
    var under = topScreen();
    return under && under.def.bare && under.def.beyond ? under.def.beyond(dir) : null;
  }
  /* The first focusable of the scope within `el`, if any. */
  function firstIn(el) {
    var items = TV.focus.all();
    for (var i = 0; i < items.length; i++) if (el.contains(items[i])) return items[i];
    return null;
  }
  /* The focus on the tabs, drawn as one white shape that flows from tab to tab (tv-app.css). Two
     pills of one size make it, the lead quicker, so it draws out as it goes and its ends stay round;
     each sets off from where it is drawn, so a move made mid-flow turns back without a jump. Each
     pill is drawn in three layers, its ring's blue, its ring's black and its white, and each layer
     lies over both pills' layers below it, so the ring runs round the two as one.
     Measured on the stage, which tv.js scales. With no MutationObserver each tab draws its own. */
  function glide(tabs) {
    if (!tabs || !window.MutationObserver) return;
    var shape = document.createElement('span');
    shape.className = 'tva-glide';
    shape.setAttribute('aria-hidden', 'true');
    var pills = [[], []];
    var kinds = ['tva-gl-ring', 'tva-gl-ring is-lead', 'tva-gl-gap', 'tva-gl-gap is-lead', 'tva-gl-fill', 'tva-gl-fill is-lead'];
    for (var i = 0; i < kinds.length; i++) {
      var part = shape.appendChild(document.createElement('span'));
      part.className = kinds[i];
      pills[i % 2].push(part);
    }
    tabs.insertBefore(shape, tabs.firstChild);
    tabs.className += ' has-glide';
    var on = false;

    // Where a pill is drawn now, mid-flow or not: its centre and its size.
    function pose(node) {
      var look = window.getComputedStyle(node);
      var m = /matrix\(([^)]*)\)/.exec(look.transform || look.webkitTransform || '');
      var v = m ? m[1].split(',') : [1, 0, 0, 1, 0, 0];
      var w = node.offsetWidth, h = node.offsetHeight;
      return { x: Number(v[4]) + w / 2, y: Number(v[5]) + h / 2, w: Number(v[0]) * w, h: Number(v[3]) * h };
    }
    function put(pill, w, h, x, y, sx, sy) {
      var move = 'translate(' + x.toFixed(2) + 'px,' + y.toFixed(2) + 'px) scale(' + sx.toFixed(4) + ',' + sy.toFixed(4) + ')';
      for (var j = 0; j < pill.length; j++) {
        pill[j].style.width = w + 'px';
        pill[j].style.height = h + 'px';
        pill[j].style.webkitTransform = pill[j].style.transform = move;
      }
    }
    function follow() {
      var at = tabs.querySelector('.tva-tab.is-f');
      if (!at || !at.offsetWidth) {
        // It fades where it stands.
        if (on) shape.className = 'tva-glide';
        on = false;
        return;
      }
      // It grows as the focused tab does, which under reduced motion it does not, nor does it flow.
      var look = window.getComputedStyle(pills[1][0]);
      var grow = parseFloat(look.transitionDuration || look.webkitTransitionDuration) > 0 ? 1.06 : 1;
      var w = at.offsetWidth, h = at.offsetHeight;
      // A nudge at the bar's end moves the tab: the shape goes with it.
      var nudge = /translate\((-?[\d.]+)px, *(-?[\d.]+)px\)/.exec(at.style.transform || at.style.webkitTransform || '');
      var x = at.offsetLeft + (nudge ? Number(nudge[1]) : 0), y = at.offsetTop + (nudge ? Number(nudge[2]) : 0);
      // Coming to the tabs it rises from a little under the tab; on them each pill flows on from where it is.
      var from = [];
      for (var k = 0; k < pills.length; k++) from.push(on ? pose(pills[k][0]) : { x: x + w / 2, y: y + h / 2, w: w * grow * 0.9, h: h * grow * 0.9 });
      shape.className = 'tva-glide is-set' + (on ? ' is-on' : '');
      for (k = 0; k < pills.length; k++) put(pills[k], w, h, from[k].x - w / 2, from[k].y - h / 2, from[k].w / w, from[k].h / h);
      void shape.offsetWidth;
      shape.className = 'tva-glide is-on';
      for (k = 0; k < pills.length; k++) put(pills[k], w, h, x, y, grow, grow);
      on = true;
    }
    var watch = new window.MutationObserver(TV.safe(follow));
    var each = tabs.querySelectorAll('.tva-tab');
    for (var n = 0; n < each.length; n++) watch.observe(each[n], { attributes: true, attributeFilter: ['class', 'style'] });
  }
  function tab(id, lit) {
    var node = document.getElementById(id);
    // The focus's own class stays: the tab may hold the focus as it is lit or put out.
    if (node) node.classList[lit ? 'add' : 'remove']('is-on');
  }

  /* `how`: 'root' clears every level first; 'still' comes without moving in. */
  function push(name, args, how) {
    var def = screens[name];
    if (!def) return;
    if (backs > 0) { waiting.push(function () { push(name, args, how); }); return; }
    if (how !== 'still') awaited = null;
    var first = !levels.length;
    if (how === 'root') while (levels.length) drop(true);
    var under = topScreen();
    var el = document.createElement('div');
    el.className = how === 'still' || first ? 'tv-scr' : 'tv-scr is-in';
    var level = { name: name, args: args || {}, def: def, el: el, was: TV.focus.current(), pushed: !how };
    shelf.appendChild(el);
    levels.push(level);
    if (how !== 'root' || first) entry();
    def.draw(el, level.args);
    rescope();
    // The focus comes onto the new screen, unless its draw put it there; a screen with nothing yet
    // holds it off the top bar, but Home, at the root, may have the bar's lit tab meanwhile.
    var now = TV.focus.current(), inside = firstIn(el);
    if (inside && !(now && el.contains(now))) TV.focus.to(inside);
    else if (!inside && (how === 'root' || first)) TV.focus.settle();
    taken(level);
    if (el.className === 'tv-scr is-in') {
      void el.offsetWidth;
      el.className = 'tv-scr';
      // The screen under fades fast as this one comes, so that the two are hardly seen through each other.
      if (under) under.el.className = 'tv-scr is-going';
    }
    if (under) {
      var hid = under.el;
      setTimeout(function () { if (topScreen() !== under) hid.className = 'tv-scr is-under'; }, how === 'still' ? 0 : DUR_MS);
    }
  }

  /* A pushed screen's content has the focus, for the first time: OK is held off for a moment. */
  function taken(level) {
    var now = TV.focus.current();
    if (!level.pushed || level.taken || !now || !level.el.contains(now)) return;
    level.taken = true;
    took = { on: now, at: Date.now() };
  }
  function hold() { took = { on: TV.focus.current(), at: Date.now() }; }
  function held() {
    return TV.focus.current() === took.on && Date.now() - took.at < OK_HOLD_MS;
  }

  /* The top level goes. `now`: at once, as the stack is cleared. */
  function drop(now) {
    awaited = null;
    var gone = levels.pop();
    var node = gone.layer || gone.el;
    if (gone.def && gone.def.leave) gone.def.leave(gone.el);
    if (now || !node.parentNode) { if (node.parentNode) node.parentNode.removeChild(node); }
    else {
      // What the focus was on stays lit as the layer goes, though the focus has left it.
      var lit = gone.layer && TV.focus.current();
      if (lit && gone.layer.contains(lit)) lit.className += ' is-kept';
      node.className += ' is-out';
      setTimeout(function () { if (node.parentNode) node.parentNode.removeChild(node); }, DUR_MS);
    }
    if (now || !levels.length) return;
    var back = topScreen();
    // Still fading out from a push, it fades straight back from where it got to.
    if (back && back.el.className === 'tv-scr is-going') back.el.className = 'tv-scr is-back';
    else if (back && back.el.className !== 'tv-scr') {
      // It fades in from nothing as the one going fades, as on a push.
      back.el.className = 'tv-scr is-hid';
      void back.el.offsetWidth;
      back.el.className = 'tv-scr is-back';
    }
    rescope(true);
    // Back under a pointer, the focus returns without sliding its row, as a pointer moves it.
    if (gone.was) TV.focus.to(gone.was, pointing ? 'pointer' : 'key');
    TV.focus.settle();
    if (!gone.layer && back && back.def.shown) back.def.shown();
    if (gone.then) gone.then();
  }

  function goBack() {
    backs += 1;
    clearTimeout(backTimer);
    backTimer = setTimeout(TV.safe(function () { backs = 0; flush(); }), BACK_WAIT_MS);
    history.back();
  }
  function flush() {
    var now = waiting;
    waiting = [];
    for (var i = 0; i < now.length; i++) now[i]();
  }

  function popped() {
    var ours = backs > 0;
    if (ours) backs -= 1;
    if (!backs) clearTimeout(backTimer);
    var top = topLevel();
    // The player, or another screen of tv.js, has Back to itself: the app's levels stay. A browser
    // that turns a Back key into history.back() too (webOS) sends that key again: its entry is put
    // back, and nothing moves.
    if (!on || !top || (!ours && Date.now() - backKeyAt < BACK_TWICE_MS)) { entry(); flush(); return; }
    if (!top.layer && top.def.back && top.def.back()) entry();
    else if (levels.length > 1) drop(false);
    else { entry(); askLeave(); }
    flush();
  }

  function askLeave() {
    TV.dialog({
      title: 'Leave mediaman?',
      text: 'The TV goes back to its remote-only screen. Phones can still play here.',
      buttons: [{ label: 'Stay' }, { label: 'Leave', go: TV.leave }],
    });
  }

  TV.screen = {
    add: function (name, def) { screens[name] = def; },
    push: function (name, args) { push(name, args); },
    pop: function () { if (levels.length > 1) goBack(); },
    root: function (name, args) { push(name, args, 'root'); },
    top: function () { var s = topScreen(); return s ? s.name : null; },
    hold: hold,
    instead: function (gone, node) {
      for (var i = 0; i < levels.length; i++) if (levels[i].was === gone) levels[i].was = node;
    },
    ready: function (el) {
      var top = topScreen();
      if (awaited && awaited.el === el) {
        var kept = awaited;
        awaited = null;
        land(kept);
      } else if (top && top.el === el && !TV.focus.current()) TV.focus.settle();
      if (top && top.el === el) taken(top);
    },
  };

  TV.layer = function (el, opts) {
    opts = opts || {};
    if (backs > 0) { waiting.push(function () { TV.layer(el, opts); }); return; }
    // One that comes late, as an answer to a press, once the app has given the TV up, is not shown.
    if (left || window.MMTV.mode() !== 'idle') return;
    // Drawn once in its first state, then let go to its resting one, which its CSS moves to as a transition.
    el.className += ' is-in';
    over.appendChild(el);
    void el.offsetWidth;
    el.className = el.className.replace(' is-in', '');
    levels.push({ layer: el, key: opts.key, was: TV.focus.current() });
    entry();
    rescope();
    TV.focus.settle(opts.focus);
  };
  /* The top layer goes, and `then` runs once it has. */
  TV.close = function (then) {
    var top = topLevel();
    if (!top || !top.layer) return;
    top.then = then;
    goBack();
  };

  TV.dialog = function (opts) {
    var dim = element('div', 'tvx-dim');
    var box = dim.appendChild(element('div', 'tvx-dlg'));
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.appendChild(element('h2', '', opts.title));
    if (opts.text) box.appendChild(element('p', '', opts.text));
    var row = TV.focus.row(box.appendChild(element('div', 'tvx-btns')));
    for (var i = 0; i < opts.buttons.length; i++) {
      var button = row.appendChild(element('button', 'tvx-btn', opts.buttons[i].label));
      button.setAttribute('type', 'button');
      button.setAttribute('data-f', '');
      button.onclick = pressed(opts.buttons[i].go);
    }
    TV.layer(dim, { focus: opts.focus || 0 });
  };
  /* Play pressed over a film someone else is watching (`got`, the 409 in_use answer): asked first,
     Cancel to hand, `play` once they say so. */
  TV.stopFirst = function (got, play) {
    TV.dialog({
      title: 'Stop what is playing?',
      text: (got.title ? '“' + got.title + '”' : 'Something') + ' is playing for ' + (got.by ? TV.namesOf([got.by].concat(got.together || [])) : 'someone else') + '. Stop it and play this?',
      buttons: [{ label: 'Cancel' }, { label: 'Play this', go: play }],
    });
  };
  function pressed(go) {
    return TV.safe(function () { TV.close(go); });
  }

  var toastTimer = null;
  /* *words* are text, markup where *isHtml*, or a node made for it. *kind* is how it is said:
     'is-over' for news of the film that plays, at the top and clear of its subtitles. It stays for
     *ms*, where given. */
  TV.toast = function (words, isHtml, kind, ms) {
    if (!toastNode) return;
    // Both stand on one line at the foot: the news takes the tip's place.
    untip();
    if (words && words.nodeType) { toastNode.textContent = ''; toastNode.appendChild(words); }
    else if (isHtml) toastNode.innerHTML = words;
    else toastNode.textContent = words;
    // A sentence too long for one line takes two, and stays long enough to read.
    var long = typeof words === 'string' && words.length > 90;
    toastNode.className = 'tvx-toast on' + (kind ? ' ' + kind : '') + (long ? ' long' : '');
    clearTimeout(toastTimer);
    // Where it stands stays as it goes: it leaves from there.
    toastTimer = setTimeout(function () { toastNode.className = toastNode.className.replace(' on', ''); }, ms || (long ? 10000 : TOAST_MS));
  };
  /* The toast goes: any, or one of *kind* alone; *cut* at once, with no fade. */
  TV.hush = function (kind, cut) {
    if (!toastNode || (kind && !toastNode.classList.contains(kind))) return;
    clearTimeout(toastTimer);
    toastNode.className = toastNode.className.replace(' on', '') + (cut ? ' is-cut' : '');
  };

  /* ── keys ── */

  var CODES = {
    37: 'left', 38: 'up', 39: 'right', 40: 'down', 13: 'ok',
    10009: 'back', 461: 'back', 27: 'back', 8: 'back',
    415: 'play', 19: 'pause', 10252: 'playpause', 179: 'playpause', 413: 'stop', 178: 'stop',
    412: 'rewind', 417: 'forward', 227: 'rewind', 228: 'forward',
    10232: 'previous', 10233: 'next', 177: 'previous', 176: 'next',
    403: 'red', 404: 'green', 405: 'yellow', 406: 'blue', 183: 'red', 184: 'green', 185: 'yellow', 186: 'blue',
  };
  // webOS names some keys "Unidentified" and Android TV browsers give some no code: the name is the other way.
  var NAMES = {
    ArrowLeft: 'left', Left: 'left', ArrowUp: 'up', Up: 'up', ArrowRight: 'right', Right: 'right',
    ArrowDown: 'down', Down: 'down', Enter: 'ok', GoBack: 'back', BrowserBack: 'back', Escape: 'back', Esc: 'back',
    MediaPlay: 'play', MediaPause: 'pause', MediaPlayPause: 'playpause', MediaStop: 'stop',
    MediaRewind: 'rewind', MediaFastForward: 'forward', MediaTrackPrevious: 'previous', MediaTrackNext: 'next',
    ColorF0Red: 'red', ColorF1Green: 'green', ColorF2Yellow: 'yellow', ColorF3Blue: 'blue',
  };
  var MOVES = { left: 1, right: 1, up: 1, down: 1 };

  TV.keyOf = function (e) { return CODES[e.keyCode] || NAMES[e.key] || null; };

  function typing(node) {
    return Boolean(node) && /^(INPUT|TEXTAREA)$/.test(node.tagName || '');
  }

  var okAt = -Infinity;
  /* Whether this OK is one more of a quick run that the app took the first of: it opened a film, or
     another of tv.js's screens, which the rest of the run is not for. */
  function burst() {
    var now = Date.now(), run = now - okAt < OK_BURST_MS;
    if (on || run) okAt = now;
    return !on && run;
  }

  function onKey(e) {
    if (TV.keyOf(e) === 'ok' && burst()) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      return;
    }
    if (!on) return;
    stirred();
    // tv.js's idle screen, under the app, is not pressed too.
    if (e.stopPropagation) e.stopPropagation();
    var what = TV.keyOf(e);
    // A field keeps its own keys: delete and Escape edit it, Enter sends it, letters type.
    if (typing(e.target) && (e.keyCode === 8 || e.keyCode === 27 || what === 'ok' || !what)) return;
    if (!what) return;
    if (e.preventDefault) e.preventDefault();
    // A key may move what lies under a resting pointer (Back on Home takes it to the first row).
    aim(null);
    if (MOVES[what]) {
      if (pointing) tipDone();
      pointer(false);
      untip();
    }
    if (what === 'back') {
      var gap = Date.now() - backKeyAt;
      var again = e.repeat || gap < BACK_REPEAT_MS || (keyUps && backDown && gap < BACK_HELD_MS);
      backKeyAt = Date.now();
      backDown = true;
      // A held Back is one press, not a climb out of the app.
      if (again) return;
    }
    var top = topLevel();
    var own = top && (top.layer ? top.key : top.def.key);
    if (own && own(what, e)) return;
    if (what === 'back') goBack();
    else if (what === 'ok') { if (!e.repeat && !held()) TV.focus.ok(); }
    else if (MOVES[what]) TV.focus.press(what, e.repeat);
  }

  /* ── the pointer ── */

  var pointedFrom = null, pointedOver = null, stillTimer = null, wheelAt = 0, pointing = false;
  var aimed = null, aimTimer = null, aimSpent = false, tipSeen = false, tipNode = null, tipTimer = null, tipReadTimer = null, tipAt = 0;

  function pointer(want) {
    if (want === pointing) return;
    pointing = want;
    if (want) { root.classList.add('tv-ptr'); tip(); return; }
    root.classList.remove('tv-ptr');
    aim(null);
    untip();
  }

  function onMove(e) {
    if (!on) return;
    // A drift, a page moving under a still pointer, the first move a browser tells of as the page
    // loads, and what lies under the pointer as a key is pressed are no moves of the pointer's.
    if (!window.MMTV.moved(e)) return;
    var was = pointing, from = pointedFrom;
    pointedFrom = [e.clientX, e.clientY];
    stirred();
    pointer(true);
    clearTimeout(stillTimer);
    // A pointer lying still, hidden by then, no longer scrolls the screen or pages a row.
    stillTimer = setTimeout(function () { aim(null); }, window.MMTV.STILL_MS);
    var item = TV.focus.under(e.target), before = pointedOver;
    pointedOver = item;
    // Only a move from one focusable onto another moves the focus, not one over what has slid
    // under the pointer since (a row paged, a page scrolled).
    var slid = from && document.elementFromPoint && TV.focus.under(document.elementFromPoint(from[0], from[1])) === item;
    if (item && (!was || (item !== before && !slid))) TV.focus.to(item, 'pointer');
    aimSpent = false;
    aim(pagerOf(e.target) || edgeOf(e.clientY));
  }

  function pagerOf(node) {
    for (; node && node.nodeType === 1; node = node.parentNode) if (node.mmPage) return node.mmPage;
    return null;
  }
  function scroller(dir) {
    return function () {
      var top = topLevel();
      // Over a dialog or a panel, the top and foot are the screen's under it: they do nothing.
      if (!top || top.layer) return false;
      if (top.def.scroll) return top.def.scroll(dir);
      var was = TV.focus.current();
      TV.focus.move(dir > 0 ? 'down' : 'up');
      return TV.focus.current() !== was;
    };
  }
  var upward = scroller(-1), downward = scroller(1);
  /* The screen's top or foot, in stage pixels, where the pointer is at `y`. */
  function edgeOf(y) {
    var scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
    var at = (y - (window.innerHeight - 1080 * scale) / 2) / scale;
    return at < EDGE ? upward : at > 1080 - EDGE ? downward : null;
  }

  /* What the pointer rests on acts after REST_MS still, then each REPEAT_MS while it has further to
     go and the pointer stays: it hides after MMTV.STILL_MS, and what it rested on waits for its next move. */
  function aim(act) {
    if (act === aimed) {
      if (act && !aimTimer && !aimSpent) aimTimer = setTimeout(again, REPEAT_MS);
      return;
    }
    clearTimeout(aimTimer);
    aimTimer = null;
    aimSpent = false;
    aimed = act;
    if (act) aimTimer = setTimeout(again, REST_MS);
  }
  var again = TV.safe(function () {
    aimTimer = null;
    var top = topLevel();
    // A dialog or panel over the screen holds what is under it still.
    // With nothing further to go, it waits until the pointer moves again.
    if (!aimed || (top && top.layer)) return;
    if (aimed() === false) aimSpent = true;
    else aimTimer = setTimeout(again, REPEAT_MS);
  });
  /* A click on a row's arrow pages at once: the rest that would page too waits a turn. */
  function onDown(e) {
    if (tipNode && Date.now() - tipAt >= TIP_SEEN_MS) untip();
    if (!aimed || pagerOf(e.target) !== aimed) return;
    clearTimeout(aimTimer);
    aimTimer = setTimeout(again, REPEAT_MS);
  }

  function tipWords() {
    var agent = (window.navigator && window.navigator.userAgent) || '';
    var lead = 'Tip: to move from poster to poster with the arrows, ';
    if (/Tizen/i.test(agent)) return lead + 'press the middle button of the remote to leave pointer mode.';
    if (/Web0S|webOS/i.test(agent)) return lead + 'press any arrow on the remote.';
    if (/TV ?Bro/i.test(agent)) return lead + 'turn on direct navigation in TV Bro’s menu.';
    return 'Tip: switch your remote to arrow mode to move from poster to poster.';
  }
  /* As a pointer moves, once on a TV: until it has stayed up to be read, or the arrows were used
     after a pointer. A wheel turn says nothing of pointer mode: a TV's link mode sends its arrows so. */
  function tip() {
    if (tipSeen || tipNode) return;
    try { if (localStorage.getItem(TIP_DONE)) return; } catch (e) { return; }
    tipNode = element('div', 'tvx-tip');
    tipNode.setAttribute('role', 'status');
    tipNode.appendChild(element('p', 'tvx-tip-t', tipWords()));
    var ok = tipNode.appendChild(element('button', 'tvx-tip-x', 'Got it'));
    ok.setAttribute('type', 'button');
    ok.onclick = TV.safe(function () { tipSeen = true; tipDone(); untip(); });
    over.appendChild(tipNode);
    void tipNode.offsetWidth;
    tipNode.className = 'tvx-tip on';
    tipAt = Date.now();
    tipTimer = setTimeout(TV.safe(untip), TIP_MS);
    // Up long enough to be read, it is done with on this TV.
    tipReadTimer = setTimeout(TV.safe(tipDone), TIP_SEEN_MS);
  }
  function untip() {
    clearTimeout(tipTimer);
    if (!tipNode) return;
    clearTimeout(tipReadTimer);
    if (Date.now() - tipAt >= TIP_SEEN_MS) tipSeen = true;
    var gone = tipNode;
    tipNode = null;
    gone.className = 'tvx-tip';
    setTimeout(function () { if (gone.parentNode) gone.parentNode.removeChild(gone); }, DUR_MS);
  }
  function tipDone() {
    try { localStorage.setItem(TIP_DONE, '1'); } catch (e) { /* It comes again at the next opening. */ }
  }
  function onWheel(e) {
    if (!on) return;
    stirred();
    // A TV browser's link mode sends Left and Right as sideways turns, deltaX alone; wheelDelta is
    // a sideways turn's too, so it counts only where the event has neither axis of its own.
    var dx = e.deltaX || -(e.wheelDeltaX || 0), dy = e.deltaY || -(e.wheelDeltaY || 0);
    if (!dx && !dy) dy = -(e.wheelDelta || 0);
    if (e.preventDefault) e.preventDefault();
    var at = Date.now();
    if ((!dx && !dy) || at - wheelAt < WHEEL_MS) return;
    wheelAt = at;
    if (Math.abs(dx) > Math.abs(dy)) TV.focus.press(dx > 0 ? 'right' : 'left');
    else TV.focus.press(dy > 0 ? 'down' : 'up');
  }

  function fit() {
    var scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
    var move = 'translate(' + (window.innerWidth - 1920 * scale) / 2 + 'px,' + (window.innerHeight - 1080 * scale) / 2 + 'px) scale(' + scale + ')';
    stage.style.webkitTransform = stage.style.transform = move;
    over.style.webkitTransform = over.style.transform = move;
  }

  /* ── opening, and opening again where it was after a reload ── */

  var restore = null;
  var awaited = null;        // {el, f, ref}: where the focus goes once that screen's content has come
  var stirredAt = -Infinity, asked = false;

  /* Someone is at the app: a focus still to be put back would only take it from them. */
  function stirred() {
    stirredAt = Date.now();
    awaited = null;
  }

  /* The focus on the card it was on, found by what it shows, nearest its old place; or on that place. */
  function land(kept) {
    var items = TV.focus.all(), best = null, off = Infinity;
    for (var i = 0; kept.ref && i < items.length; i++) {
      if (items[i].mmCard && String(items[i].mmCard.ref) === kept.ref && Math.abs(i - kept.f) < off) {
        best = items[i];
        off = Math.abs(i - kept.f);
      }
    }
    if (best) TV.focus.to(best);
    else TV.focus.settle(kept.f);
  }

  function keptRoute() {
    try {
      var kept = JSON.parse(localStorage.getItem(KEPT_ROUTE) || 'null');
      localStorage.removeItem(KEPT_ROUTE);
      var age = Date.now() - (kept && kept.at);
      return kept && kept.route && kept.route.length && age >= 0 && age < RESTORE_MS ? kept : null;
    } catch (e) { return null; }
  }

  /* Who is watching is asked anew on a cold open, from the poll: a picker put back has no faces,
     and a splash put back waits for a first screen that only a cold open puts up. */
  function opensCold(name) { return name === 'who' || name === 'wait'; }

  function keepRoute() {
    if (!started) return;
    var route = [];
    for (var i = 0; i < levels.length; i++) if (!levels[i].layer) route.push({ name: levels[i].name, args: levels[i].args });
    if (!route.length || opensCold(route[0].name)) return;
    var top = topLevel(), at = top && !top.layer ? TV.focus.current() : null;
    var kept = { route: route, f: at ? TV.focus.place() : -1, at: Date.now() };
    if (at && at.mmCard && at.mmCard.ref) kept.ref = String(at.mmCard.ref);
    try {
      localStorage.setItem(KEPT_ROUTE, JSON.stringify(kept));
    } catch (e) { /* It opens on Home. */ }
  }

  /* Whether the app is in use, so that a new version waits: a key a moment ago, a menu or dialog
     open, or a phone asked to type. Words left in a field with no key since hold nothing up. */
  function busy() {
    if (!on) return false;
    if (asked || Date.now() - stirredAt < QUIET_MS) return true;
    for (var i = 0; i < levels.length; i++) if (levels[i].layer) return true;
    return false;
  }

  function start() {
    started = true;
    var route = restore && restore.route;
    // A picker or splash an older page kept opens cold, as keepRoute would have it: the poll decides it.
    restore = restore && !opensCold(route[0].name) && screens[route[0].name] ? restore : null;
    if (restore) {
      for (var i = 0; i < route.length && screens[route[i].name]; i++) push(route[i].name, route[i].args, i ? 'still' : 'root');
      // Where the screen's content comes late, the focus lands again as it comes.
      awaited = { el: topScreen().el, f: restore.f, ref: typeof restore.ref === 'string' ? restore.ref : null };
      land(awaited);
      restore = null;
      return;
    }
    // Who is watching puts up the first screen, maybe only once the one person is chosen.
    if (TV.people && TV.people.cold) TV.people.cold();
    else push('home', {}, 'root');
  }

  function wire() {
    var go = function (id, fn) { var node = document.getElementById(id); if (node) node.onclick = TV.safe(fn); };
    go('tva-back', goBack);
    go('tva-home', function () {
      if (TV.screen.top() !== 'home' || levels.length > 1) push('home', {}, 'root');
      else if (levels[0].def.back) levels[0].def.back();
    });
    go('tva-search', function () { if (screens.search && TV.screen.top() !== 'search') push('search'); });
    go('tva-me', function () { if (TV.people && TV.people.menu) TV.people.menu(); });
    TV.focus.row(bar, { entry: entryTab, beyond: pastBar });
    glide(bar.querySelector('.tva-tabs'));
    document.addEventListener('keydown', TV.safe(onKey), true);
    document.addEventListener('keyup', TV.safe(function (e) {
      // A keyup with no keydown before it (a browser may send it first) says nothing of the keys.
      if (TV.keyOf(e) !== 'back' || !backDown) return;
      keyUps = true;
      backDown = false;
    }), true);
    document.addEventListener('mousemove', TV.safe(onMove), false);
    document.addEventListener('mousedown', TV.safe(onDown), false);
    // A pointer that leaves the page rests on nothing.
    document.addEventListener('mouseout', TV.safe(function (e) { if (!e.relatedTarget) aim(null); }), false);
    // A wheel listener on the document is passive unless it says not, and its preventDefault is ignored.
    var active = false;
    try {
      var probe = Object.defineProperty({}, 'passive', { get: function () { active = { passive: false }; return false; } });
      window.addEventListener('mm-probe', null, probe);
      window.removeEventListener('mm-probe', null, probe);
    } catch (e) { /* An older browser takes a boolean alone. */ }
    document.addEventListener('wheel', TV.safe(onWheel), active);
    document.addEventListener('mousewheel', TV.safe(onWheel), active);
    window.addEventListener('popstate', TV.safe(popped), false);
    window.addEventListener('resize', fit, false);
    window.addEventListener('pagehide', TV.safe(keepRoute), false);
    window.addEventListener('beforeunload', TV.safe(keepRoute), false);
    window.MMTV.onMode(TV.safe(check));
    // Not put away with the app: a phone typing holds off the reload after a crash too.
    window.MMTV.onPoll(function (got) { TV.mark('poll'); asked = Boolean(got && (got.search_asked || got.search_text)); });
    setTimeout(function () { try { tellLoad(); } catch (e) { /* Nothing is told. */ } }, CHECK_MS);
    window.MMTV.holdReload(TV.safe(busy));
    window.MMTV.onReload(TV.safe(keepRoute));
    var ready = TV.safe(function () {
      loaded = true;
      var search = document.getElementById('tva-search');
      if (search && !screens.search) search.setAttribute('hidden', '');
      check();
    });
    if (document.readyState && document.readyState !== 'loading') ready();
    else document.addEventListener('DOMContentLoaded', ready, false);
    fit();
  }

  try {
    if (floor()) {
      restore = keptRoute();
      wire();
    }
  } catch (e) {
    fail();
  }
})();
