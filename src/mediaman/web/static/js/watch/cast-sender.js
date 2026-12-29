/* Playing on a Chromecast or a TV with Google Cast: a way of Play on (watch/play-on.js), and what
 * keeps a title's place and goes on with it while the TV plays and no player follows it. The script
 * is on a page only where an admin allows Google's; Google's own is asked for once the page is idle,
 * so that the TVs are known by the time somebody opens Play on, or while a title plays on a TV.
 * It is not asked for while the panel over Watch (watch/you.js), where passwords and keys are typed,
 * is open, or may still open as the page loads, nor while "Confirm it’s you" (core/reauth.js) asks for
 * a password: what waits for it goes on once they are shut.
 *
 *   MM.castSender.now()        what plays where no player of this page follows it, or null
 *   MM.castSender.over()       how the last such play went by itself, or null
 *   MM.castSender.on(fn)       called as that may have changed, with what over() says as it goes
 *   MM.castSender.play(), .pause(), .toggle(), .seek(s), .setVolume(0..1), .setMuted(bool)
 *   MM.castSender.start({quality} | {subtitle, audio} | {next: true} | {previous: true})
 *                              another stream on the same TV; an episode's own position_s, if given
 *   MM.castSender.cancel()     the next episode does not begin by itself
 *   MM.castSender.stop()       a promise of {position_s, saved}
 *   MM.castSender.holds(key)   whether this browser plays the title on a TV
 *   MM.castSender.touched()    whether Google's script has been added to this page, come or not
 *
 * The TV gets the address of one stream, with a ticket in it, and no session; the ticket reads the
 * stream's text subtitles too, given to the TV as tracks it shows or hides as it plays. That address is never
 * stored here: a page that comes later reads it from the TV. What is stored is bound to the account
 * that is signed in, and is not there for another.
 *
 * Requires: core/api.js. Uses: watch/play-on.js and core/reauth.js, where the page has them.
 */
(function (global) {
  'use strict';

  var MM = global.MM;
  var playOn = MM.playOn;

  var SDK = 'https://www.gstatic.com/cv/js/sender/v1/cast_sender.js?loadCastFramework=1';
  var SDK_WAIT_MS = 15000;
  var LOAD_WAIT_MS = 45000;
  var REJOIN_WAIT_MS = 10000;
  /* A place this far past the one a stream started at has been played to. */
  var MOVED_S = 3;
  /* A TV that was lost may come back for this long. */
  var LOST_MS = 120000;
  /* One that is back and says nothing for this long is not followed any more, and left to play. */
  var SILENT_MS = 10 * 60 * 1000;
  var TICK_MS = 500;
  var BEAT_MS = 5000;
  /* A page in the background hardly runs: it counts as there for this long after its last beat. */
  var ALIVE_MS = 90000;
  /* As long as a ticket plays, where the server's answer does not say. */
  var RECORD_MS = 6 * 60 * 60 * 1000;
  /* Pages look for a TV by themselves until it was not found so often. */
  var MISSES = 3;
  var SAVE_MS = 10000;
  var STOP_WAIT_MS = 10000;
  var START_WAIT_MS = 120000;
  var PAGE_WAIT_MS = 15000;
  var PRESSES_SETTLE_MS = 300;
  /* How long Chrome may search before there is no TV. */
  var SEARCH_MS = 4000;
  /* How long after it opens a page that is never idle loads Google's script all the same. */
  var IDLE_MS = 3000;
  var COUNTDOWN_MS = 10000;
  /* Where the person skips them by themselves, an intro or credits a scene follows count down
     this long first, as in the player, and a press keeps them. */
  var SKIP_COUNT_S = 5;
  var COUNT_OLD_MS = 60000;
  /* "Are you still watching?": after this many episodes that began by themselves, or this long
     without a sign of anybody. */
  var ASK_AFTER_EPISODES = 3;
  var ASK_AFTER_MS = 2 * 60 * 60 * 1000;
  var STILL_MS = 10 * 60 * 1000;
  var AUTOPLAY_KEY = 'mediaman.watch.autoplay';
  var KEEP_ALIVE_MS = 60000;
  var VOLUME_MS = 150;
  /* A stream the TV lost is opened again once in this long, however often the TV says so; meanwhile
     mediaman, restarting, is waited for. */
  var REVIVE_MS = 60000;
  var REVIVE_EVERY_MS = 3000;
  /* Past this a TV that has not said it did what was pressed is taken at its word. */
  var ANSWER_MS = 10000;
  var RECORD = 'mediaman.watch.cast';
  var KEPT = 'mediaman.watch.cast.kept';
  var HLS = 'application/vnd.apple.mpegurl';

  var NOT_TAKEN = { title: 'The TV didn’t start', line: 'It didn’t take the picture. Choose it again, or watch here.' };
  var NO_SCRIPT = { title: 'Chromecast isn’t answering', line: 'Google’s script didn’t load. A blocker may stop it. A paired TV works without it.' };
  var NOT_REACHED = { title: 'The TV didn’t answer', line: 'Check that it is on and on the same network, then choose it again.' };

  var now = function () { return Date.now(); };
  var me = Array.prototype.map.call(global.crypto.getRandomValues(new Uint8Array(8)), function (b) {
    return (b < 16 ? '0' : '') + b.toString(16);
  }).join('');

  /* Whose page this is: it says nothing of the account. */
  var account = document.body.getAttribute('data-cast-account') || '';

  /* What Google's script answers, or `other` where it fails. */
  function safely(fn, other) {
    try { return fn(); } catch (err) { return other; }
  }

  function refusal(code, say) { return Object.assign(new Error(code), { code: code, say: say }); }

  /* ---- Google's script -------------------------------------------------- */

  var supported = !!(global.isSecureContext && global.chrome && global.navigator.presentation);
  var tag = null;
  var added = false; // a script that ran stays in the page, whatever becomes of its tag
  var loading = null;
  var failed = false;
  var context = null; // once the script is there
  var searching = false;

  /* Asked for once more where it failed; where it is only slow it is waited for, however late. */
  function loadSdk() {
    if (context) return Promise.resolve();
    if (loading) return loading;
    if (barred()) return new Promise(function (resolve) { held.push(resolve); }).then(loadSdk);
    var mine = loading = new Promise(function (resolve, reject) {
      if (!supported) { reject(refusal('failed', NO_SCRIPT)); return; }
      var timer = setTimeout(function () { over(false); }, SDK_WAIT_MS);
      function over(ok) {
        clearTimeout(timer);
        if (ok) resolve();
        else reject(refusal('failed', NO_SCRIPT));
      }
      heard = over;
      global.__onGCastApiAvailable = arrived;
      if (safely(function () { return global.chrome.cast.isAvailable && !!global.cast.framework; }, false)) arrived(true);
      else if (!tag) addTag();
    });
    mine.then(null, function () {
      loading = null;
      failed = true;
      changed();
    });
    return mine;
  }

  var heard = null;

  function addTag() {
    /* The panel and its sheets, which stand on the body, shut without emptying their fields, and the
       script reads the page. */
    var typed = document.querySelectorAll('#you input, #you textarea, .gl-veil input, .gl-veil textarea');
    Array.prototype.forEach.call(typed, function (field) {
      if (field.type !== 'checkbox' && field.type !== 'radio') field.value = '';
    });
    tag = document.createElement('script');
    tag.src = SDK;
    tag.referrerPolicy = 'no-referrer';
    tag.onerror = function () { arrived(false); };
    added = true;
    document.head.appendChild(tag);
  }

  function arrived(ok) {
    if (context) return;
    if (ok) ok = safely(function () { setUp(); return true; }, false);
    if (ok) {
      failed = false;
      search();
    } else {
      context = null;
      if (tag) tag.remove();
      tag = null;
    }
    heard(ok);
    changed();
  }

  var searchTimer = null;
  function search() {
    searching = true;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { searching = false; changed(); }, SEARCH_MS);
  }

  function setUp() {
    var framework = global.cast.framework;
    context = framework.CastContext.getInstance();
    context.addEventListener(framework.CastContextEventType.CAST_STATE_CHANGED, changed);
    context.addEventListener(framework.CastContextEventType.SESSION_STATE_CHANGED, onSession);
    context.setOptions({
      receiverApplicationId: global.chrome.cast.media.DEFAULT_MEDIA_RECEIVER_APP_ID,
      /* A page opened later joins what an earlier one of this browser began. */
      autoJoinPolicy: global.chrome.cast.AutoJoinPolicy.ORIGIN_SCOPED,
    });
  }

  function available() {
    return !!context && safely(function () {
      return context.getCastState() !== global.cast.framework.CastState.NO_DEVICES_AVAILABLE;
    }, false);
  }

  /* It is not known yet whether there is a TV. */
  function looking() { return !failed && !available() && (!context || searching); }

  var watchers = [];
  function tell(over) { watchers.slice().forEach(function (fn) { fn(over || null); }); }

  function changed(over) {
    if (playOn) playOn.changed();
    tell(over && over.reason ? over : null);
  }

  /* ---- the panel over Watch ----------------------------------------------- */

  var panel = document.getElementById('you');
  var ran = false; // the page's scripts have all run, so the panel is open if the address said so
  var held = [];
  var soon = null;

  function barred() {
    if (MM.reauth && MM.reauth.asking()) {
      // The dialog says nothing as it shuts, so it is looked for again.
      if (!soon) soon = setTimeout(function () { soon = null; free(); }, TICK_MS);
      return true;
    }
    return !!panel && (!ran || !panel.hidden);
  }

  function free() {
    if (barred()) return;
    held.splice(0).forEach(function (go) { go(); });
    keepHere();
  }

  if (panel) {
    document.addEventListener('DOMContentLoaded', function () { ran = true; free(); });
    new global.MutationObserver(free).observe(panel, { attributeFilter: ['hidden'] });
  }

  /* ---- what plays, for the pages that come later -------------------------- */

  function readStored(name) {
    try {
      return JSON.parse(global.localStorage.getItem(name));
    } catch (err) {
      return null;
    }
  }

  function store(name, value) {
    try {
      if (value) global.localStorage.setItem(name, JSON.stringify(value));
      else global.localStorage.removeItem(name);
    } catch (err) { /* Without it a reload does not find the TV again. */ }
  }

  function readRecord() {
    var rec = readStored(RECORD);
    var mine = rec && rec.account === account && typeof rec.stream === 'string';
    /* One saved without its end runs out as long after it was saved as any other. */
    return mine && now() < (rec.until || rec.at + RECORD_MS) ? rec : null;
  }

  /* Another page that is open has it. */
  function livesElsewhere(rec) { return !!rec.owner && rec.owner !== me && now() - rec.beat < ALIVE_MS; }

  /* One whose player follows it, or that is just putting another stream on the TV, keeps it; one
     that only keeps the place makes way. */
  function ownedElsewhere(rec) { return livesElsewhere(rec) && (!rec.soft || rec.busy); }

  function note(p, left) {
    p.noted = now();
    if (!account) return;
    store(RECORD, {
      account: account,
      session: p.session.getSessionId(),
      stream: p.stream.stream_id,
      until: p.stream.until,
      key: p.title.rating_key,
      place: p.at(),
      played: p.played,
      owner: left ? '' : me,
      soft: !p.followed,
      busy: p.changing,
      wait: left && p.followed ? endLeft(p) : p.wait,
      ended: p.ended,
      saved: p.savedAt,
      auto: p.auto,
      beat: left ? 0 : now(),
      at: now(),
    });
  }

  /* The wait at the end of what a player that is left has followed. */
  function endLeft(p) {
    return p.ended && p.keep && p.keep.next ? { kind: 'upnext', until: p.until } : null;
  }

  /* What the player keeps is large beside the place, and changes seldom. */
  function noteKept(p) {
    if (account) store(KEPT, { account: account, stream: p.stream.stream_id, title: p.title, keep: p.keep });
  }

  function readKept(id) {
    var kept = readStored(KEPT);
    return kept && kept.account === account && kept.stream === id ? kept : {};
  }

  function forgetStored() {
    store(RECORD, null);
    store(KEPT, null);
  }

  function forget(id) {
    var rec = readRecord();
    if (rec && rec.stream === id) forgetStored();
  }

  /* Somebody signed in over the person before: without the record an open tab of theirs lets go. */
  function forgetOthers() {
    var rec = readStored(RECORD);
    if (account && rec && rec.account && rec.account !== account) forgetStored();
  }
  /* Whether this browser noted a play, of this account or another, as the page opened. */
  var noted = readStored(RECORD) !== null;
  forgetOthers();

  /* ---- a play ------------------------------------------------------------- */

  var current = null;

  /* A play on `session`; `media` is followed as the player follows its <video>. */
  function makePlay(session, title, followed) {
    var p = {
      session: session,
      title: title,
      stream: null,
      keep: null,
      followed: followed,
      done: false,
      ms: null,          // what the TV says of the stream, once it has taken it
      begun: false,      // the TV's place is the stream's, not one before it
      place: 0,
      duration: 0,
      paused: false,
      ended: false,
      error: null,
      ready: 0,
      aim: null,         // where a seek leads until the TV is there
      asked: null,       // what was pressed until the TV has done it: 'play' or 'pause'
      level: null,       // a volume on its way to the TV
      lost: null,        // when the TV was lost
      quiet: false,      // lost, then back without naming what it has
      was: '',           // what the TV said last
      played: 0,
      seen: null,        // the place and time the played seconds were last counted at
      mine: false,       // this page began it, or the server has taken a save of it here
      savedAt: null,     // the place to save until the stream plays, where that is not its start
      saving: false,
      saved: null,       // when a save was last made here, and whether it was paused
      loads: 0,
      changes: 0,
      cut: false,        // the page before was left as it changed its stream
      changing: false,   // another stream is on its way
      wait: null,        // at its end: 'upnext' or 'still', and when that is over
      skip: null,        // counting down to a skip: {marker, from, n}
      until: null,       // when the count of the player that follows it is over
      silent: false,     // joined at its end, the TV having named nothing
      auto: 0,           // episodes that began by themselves
      sign: now(),       // when somebody last pressed
      revived: -Infinity, // when a stream the TV lost was last opened again
      gone: [],
      noted: 0,
      timers: {},
    };

    var media = p.media = new EventTarget();
    function emit() {
      var types = Array.prototype.slice.call(arguments);
      types.forEach(function (type) { media.dispatchEvent(new Event(type)); });
      if (!p.followed && !p.done && current === p && String(types) !== 'timeupdate') tell();
    }
    p.emit = emit;

    function read(name, get, set) { Object.defineProperty(media, name, { get: get, set: set, enumerable: true }); }
    read('currentTime', place, seek);
    read('duration', function () { return p.duration || NaN; });
    read('paused', function () { return p.paused; });
    read('ended', function () { return p.ended; });
    read('seeking', function () { return p.aim !== null; });
    read('readyState', function () { return p.ready; });
    read('error', function () { return p.error; });
    read('buffered', function () { return { length: 0 }; });
    read('videoWidth', function () { return 0; });
    read('videoHeight', function () { return 0; });
    read('canVolume', function () {
      return safely(function () {
        var receiver = p.session.getCastDevice();
        return !(receiver && receiver.volume && receiver.volume.controlType === 'fixed');
      }, false);
    });
    read('volume', function () {
      if (p.level !== null) return p.level;
      var level = safely(function () { return p.session.getVolume(); }, 1);
      return typeof level === 'number' ? level : 1;
    }, setVolume);
    read('muted', function () { return safely(function () { return !!p.session.isMute(); }, false); }, function (muted) {
      if (p.lost !== null) return;
      quietly(p.session.setMute(!!muted));
      emit('volumechange');
    });
    media.play = function () { return command('play'); };
    media.pause = function () { command('pause').catch(function () {}); };

    function place() {
      if (p.aim !== null) return p.aim;
      if (p.ms && p.begun && p.lost === null && !p.ended) {
        var at = safely(function () { return p.ms.getEstimatedTime(); }, p.place);
        p.place = Math.max(0, Math.min(at, p.duration || Infinity));
      }
      return p.place;
    }
    p.at = place;

    function seek(to) {
      if (!p.ms || p.lost !== null || p.done) return;
      var ms = p.ms;
      var aim = p.aim = Math.max(0, Math.min(Number(to) || 0, p.duration || Infinity));
      var request = new global.chrome.cast.media.SeekRequest();
      request.currentTime = aim;
      emit('seeking', 'timeupdate');
      var landed = within(function () {
        if (ms !== p.ms || p.aim !== aim || p.done) return;
        p.aim = null;
        emit('seeked', 'timeupdate');
      });
      ms.seek(request, landed, landed);
    }

    function command(what) {
      if (!p.ms || p.lost !== null || p.done) return Promise.reject(refusal('failed'));
      var ms = p.ms;
      p.asked = what;
      setPaused(what === 'pause');
      return new Promise(function (resolve, reject) {
        var over = within(function (err) {
          if (ms === p.ms && !p.done) {
            p.asked = null;
            update();
          }
          if (err) reject(refusal('failed'));
          else resolve();
        });
        ms[what](null, function () { over(); }, over);
      });
    }

    function setPaused(paused) {
      if (p.paused === paused) return;
      if (paused) place();
      p.paused = paused;
      emit(paused ? 'pause' : 'play');
    }

    function setVolume(level) {
      if (p.lost !== null) return;
      p.level = Math.max(0, Math.min(1, Number(level) || 0));
      emit('volumechange');
      if (p.timers.volume) return;
      p.timers.volume = setTimeout(function () {
        var to = p.level;
        p.timers.volume = null;
        quietly(p.session.setVolume(to).then(null, function () {}).then(function () {
          if (p.level === to) p.level = null;
        }));
      }, VOLUME_MS);
    }

    /* What the TV says now. */
    function update(alive) {
      var ms = p.ms;
      if (!ms || p.done) return;
      var states = global.chrome.cast.media.PlayerState;
      if (alive === false || ms.playerState === states.IDLE) { idle(ms, alive); return; }
      if (ms.media && ms.media.duration > 0) p.duration = ms.media.duration;
      var before = p.was;
      p.was = ms.playerState;
      if (ms.playerState === states.BUFFERING) {
        p.ready = 1;
        if (before !== p.was) emit('waiting');
        return;
      }
      var paused = ms.playerState === states.PAUSED;
      p.begun = true;
      if (!paused) p.savedAt = null;
      if (p.asked === null) setPaused(paused);
      if (p.ready !== 4) {
        p.ready = 4;
        emit('canplay');
      }
      if (!paused && before !== p.was) emit('playing');
    }

    function idle(ms, alive) {
      var reasons = global.chrome.cast.media.IdleReason;
      if (ms.idleReason === reasons.FINISHED) {
        detach();
        p.place = p.duration || p.place;
        p.aim = null;
        p.paused = p.ended = true;
        emit('timeupdate', 'pause', 'ended');
        if (!p.followed) atEnd(p);
      } else if (ms.idleReason === reasons.ERROR) {
        place();
        detach();
        p.error = { code: 2 };
        if (p.followed) emit('error');
        /* Where another stream is on its way this one may have ended for it. */
        else if (p.changing) return;
        else if (now() - p.revived >= REVIVE_MS) revive(p);
        else goneBy(p, 'stopped', true);
      } else if (ms.idleReason === reasons.INTERRUPTED) {
        goneBy(p, 'taken');
      } else if (ms.idleReason === reasons.CANCELLED) {
        goneBy(p, 'stopped');
      } else if (alive === false) {
        /* The session's own end, or the TV lost, is told of in a moment. */
        clearTimeout(p.timers.idle);
        p.timers.idle = setTimeout(function () {
          if (ms === p.ms && p.lost === null) goneBy(p, 'stopped');
        }, 1000);
      }
    }

    function attach(ms) {
      p.ms = ms;
      p.silent = false;
      p.updated = function (alive) { if (ms === p.ms) update(alive); };
      ms.addUpdateListener(p.updated);
    }
    function detach() {
      if (p.ms) p.ms.removeUpdateListener(p.updated);
      p.ms = null;
    }
    p.attach = attach;
    p.detach = detach;
    p.update = update;

    function volumeChanged() { emit('volumechange'); }
    function mediaSaid(e) {
      if (p.done) return;
      if (p.lost !== null) find(p, p.session);
      else if ((p.ms || p.wait) && e.mediaSession && !isOurs(e.mediaSession, p.stream)) goneBy(p, 'taken');
    }
    p.join = function (joined) {
      var types = global.cast.framework.SessionEventType;
      p.leaveSession();
      p.session = joined;
      joined.addEventListener(types.VOLUME_CHANGED, volumeChanged);
      joined.addEventListener(types.MEDIA_SESSION, mediaSaid);
    };
    p.leaveSession = function () {
      var types = global.cast.framework.SessionEventType;
      p.session.removeEventListener(types.VOLUME_CHANGED, volumeChanged);
      p.session.removeEventListener(types.MEDIA_SESSION, mediaSaid);
    };
    p.join(session);

    p.timers.tick = setInterval(function () { tick(p); }, TICK_MS);

    p.face = {
      media: media,
      carriesOn: true,
      load: function (stream) { return load(p, stream); },
      /* Shows another subtitle as the stream plays on; null where only another stream can. */
      retrack: function (subtitle) {
        var ids = p.ms && !p.changing ? tracksFor(p, subtitle) : null;
        return ids && showSubtitle(p, subtitle, ids);
      },
      tracked: function () { return tracked(p); },
      stop: function () { return finish(p); },
      leave: function () {
        p.followed = false;
        p.mine = p.mine || p.own === true;
        keeps = true;
        if (!p.done) note(p);
        changed();
      },
      onGone: function (fn) { p.gone.push(fn); },
      counts: function (until) { p.until = until; },
      keep: function (kept) {
        takeKept(p, kept);
        if (p.done || current !== p) return;
        note(p);
        noteKept(p);
      },
    };
    Object.defineProperty(p.face, 'name', { get: function () { return nameOf(p); }, enumerable: true });
    Object.defineProperty(p.face, 'lost', { get: function () { return p.lost !== null && !p.done; }, enumerable: true });
    Object.defineProperty(p.face, 'quiet', { get: function () { return p.quiet && p.lost !== null && !p.done; }, enumerable: true });
    return p;
  }

  /* `fn` once: when called, or after the longest wait for the TV. */
  function within(fn) {
    var timer = setTimeout(once, ANSWER_MS);
    var called = false;
    function once(value) {
      if (called) return;
      called = true;
      clearTimeout(timer);
      fn(value);
    }
    return once;
  }

  function nameOf(p) {
    return safely(function () { return p.session.getCastDevice().friendlyName; }, '') || '';
  }

  function quietly(promise) {
    if (promise && promise.catch) promise.catch(function () { /* The TV's own word follows. */ });
  }

  function isOurs(ms, stream) {
    var info = ms.media || {};
    /* A receiver that is not Google's own may not give back what it was sent beside the address. */
    return !!info.customData && info.customData.stream === stream.stream_id ||
      !!stream.url && (info.contentId === stream.url || info.contentId === masterOf(stream.url));
  }

  /* The stream with its text subtitles as a group, beside its own address. */
  function masterOf(url) { return new URL('master.m3u8', url).href; }

  /* What the TV has named so far: nothing, where it has not spoken. */
  function mediaOn(session) { return session.getSessionObj().media || []; }

  function mediaOf(session, stream) {
    return mediaOn(session).filter(function (ms) { return isOurs(ms, stream); })[0] || null;
  }

  /* The player's count of the played time takes the place of the one made here. */
  function takeKept(p, kept) {
    p.keep = kept;
    if (kept && typeof kept.played_s === 'number') p.played = kept.played_s;
  }

  function takeStream(p, stream) {
    if (stream.title && String(stream.title.rating_key) !== String(p.title.rating_key)) {
      p.played = 0;
      p.keep = null;
    }
    p.stream = {
      stream_id: stream.stream_id,
      url: new URL(stream.url, global.location.href).href,
      /* The ticket in its address ends then, and the TV can play nothing of it after. */
      until: now() + (stream.expires_in_s ? stream.expires_in_s * 1000 : RECORD_MS),
    };
    if (stream.title) p.title = stream.title;
    if (stream.keep !== undefined) takeKept(p, stream.keep);
    p.place = stream.position_s || 0;
    p.savedAt = typeof stream.saved_s === 'number' ? stream.saved_s : null;
    p.duration = stream.duration_s || 0;
    p.paused = !!stream.paused;
    p.begun = p.ended = false;
    p.error = p.aim = p.asked = p.seen = p.skip = null;
    p.was = '';
    p.ready = 0;
  }

  /* Put `stream` on the TV; settles when the TV has taken it. */
  function load(p, stream) {
    var mine = ++p.loads;
    var superseded = function () { return p.done || mine !== p.loads; };
    if (p.done) return Promise.reject(refusal('failed', NOT_TAKEN));
    p.detach();
    takeStream(p, stream);
    p.emit('waiting');
    note(p);
    noteKept(p);

    var cast = global.chrome.cast.media;
    /* A subtitle read in windows is whole only in the master playlist's group. */
    var group = (stream.text_subtitles_windowed || []).length > 0;
    var info = new cast.MediaInfo(group ? masterOf(p.stream.url) : p.stream.url, HLS);
    info.streamType = cast.StreamType.BUFFERED;
    if (p.duration) info.duration = p.duration;
    info.metadata = metadataOf(p.title, p.stream.url);
    info.customData = { stream: stream.stream_id };
    var request = new cast.LoadRequest(info);
    request.currentTime = p.place;
    request.autoplay = !p.paused;
    if (!group) textTracks(p, stream, info, request);

    return new Promise(function (resolve, reject) {
      var timer = setTimeout(failed, LOAD_WAIT_MS);
      function failed() {
        clearTimeout(timer);
        reject(refusal(superseded() ? 'superseded' : 'failed', NOT_TAKEN));
      }
      p.session.loadMedia(request).then(function () {
        clearTimeout(timer);
        if (superseded()) { failed(); return; }
        var ms = mediaOf(p.session, p.stream);
        if (!ms) { failed(); return; }
        p.attach(ms);
        if (group && stream.subtitle_vtt) {
          var shown = trackOf(p, stream.subtitle);
          if (shown === null) { burnedIn(p, stream).then(resolve, reject); return; }
          ms.editTracksInfo(new cast.EditTracksInfoRequest([shown]), function () {}, function () {});
        }
        p.ready = 1;
        p.emit('loadedmetadata', 'durationchange');
        p.update();
        changed();
        resolve();
      }, failed);
    });
  }

  /* The text subtitles the server leaves out of the picture go to the TV as tracks of their own,
     read by the stream's ticket, so that one is turned on or off there as the stream plays on. */
  function textTracks(p, stream, info, request) {
    var ids = stream.text_subtitles || [];
    if (!ids.length) return;
    var cast = global.chrome.cast.media;
    var named = {};
    (stream.subtitle_tracks || []).forEach(function (t) { named[t.id] = t; });
    info.tracks = ids.map(function (id, i) {
      var track = new cast.Track(i + 1, cast.TrackType.TEXT);
      track.trackContentId = subtitleUrl(p, id);
      track.trackContentType = 'text/vtt';
      track.subtype = cast.TextTrackType.SUBTITLES;
      track.name = named[id] ? named[id].label : '';
      if (named[id] && named[id].language) track.language = named[id].language;
      return track;
    });
    var shown = stream.subtitle_vtt ? ids.indexOf(stream.subtitle) : -1;
    request.activeTrackIds = shown === -1 ? [] : [shown + 1];
  }

  function subtitleUrl(p, id) { return new URL('subtitles/' + id + '.vtt', p.stream.url).href; }

  /* The id of the TV's track that shows subtitle `id`: one given beside the stream, or one of
     its master playlist's group; null where the TV lists none. */
  function trackOf(p, id) {
    // A play taken up after a reload may have no address to name them by.
    if (!p.stream.url) return null;
    var urls = [subtitleUrl(p, id), new URL('subtitles/' + id + '.m3u8', p.stream.url).href];
    var tracks = safely(function () { return p.ms.media.tracks || []; }, []);
    var track = tracks.filter(function (t) {
      return urls.indexOf(safely(function () { return new URL(t.trackContentId, p.stream.url).href; }, '')) !== -1;
    })[0];
    return track ? track.trackId : null;
  }

  /* A TV that lists none of the group's tracks has the subtitle drawn into the picture instead. */
  function burnedIn(p, stream) {
    var old = p.stream.stream_id;
    return openStream(p.title.rating_key, stream.quality || 'auto', stream.subtitle, stream.audio, true).then(function (data) {
      stopOnServer(old);
      // The caller's own object, so that it hears which stream plays.
      return load(p, Object.assign(stream, {
        stream_id: data.stream_id, url: data.url, expires_in_s: data.expires_in_s, position_s: p.at(),
        text_subtitles: data.text_subtitles, text_subtitles_windowed: data.text_subtitles_windowed,
        subtitle_vtt: data.subtitle_vtt,
      }));
    });
  }

  /* Which subtitles the TV lists as tracks, and whether the one that plays is in the picture. */
  function tracked(p) {
    var given = p.keep && p.keep.given || {};
    return {
      text_subtitles: p.ms ? (given.subtitle_tracks || []).map(function (t) { return t.id; }).filter(function (id) { return trackOf(p, id) !== null; }) : null,
      subtitle_burned: !!given.subtitle && trackOf(p, given.subtitle) === null,
    };
  }

  /* The ids of the TV's tracks that show `subtitle` ("off" for none) as the stream plays on, or
     null where only another stream can: one burned into the picture, or not given as a track. */
  function tracksFor(p, subtitle) {
    var given = p.keep && p.keep.given || {};
    function idOf(id) { return trackOf(p, id); }
    if (given.subtitle && idOf(given.subtitle) === null) return null;
    if (subtitle === 'off') return [];
    var id = subtitle ? idOf(subtitle) : null;
    return id === null ? null : [id];
  }

  function showSubtitle(p, subtitle, ids) {
    var ms = p.ms;
    return new Promise(function (resolve, reject) {
      var over = within(function (ok) {
        if (!ok) { reject(refusal('failed', NOT_TAKEN)); return; }
        if (p.done || ms !== p.ms) { reject(refusal('superseded')); return; }
        var keep = p.keep || {};
        p.keep = Object.assign({}, keep, {
          subtitle: subtitle,
          given: Object.assign({}, keep.given, { subtitle: subtitle === 'off' ? null : subtitle }),
        });
        note(p);
        noteKept(p);
        changed();
        resolve();
      });
      ms.editTracksInfo(new global.chrome.cast.media.EditTracksInfoRequest(ids), function () { over(true); }, function () { over(false); });
    });
  }

  /* As the player names an episode; of a film the line is its year. */
  function episodeOf(line) { return /^(?:S(\d+) · )?E(\d+)(?: [·—] (.*))?$/.exec(line || ''); }

  /* The TV's words and picture: the poster is read by the stream's own ticket, as the TV has no
     session. */
  function metadataOf(title, url) {
    var cast = global.chrome.cast;
    var ep = episodeOf(title.subtitle);
    var data;
    if (ep) {
      data = new cast.media.TvShowMediaMetadata();
      data.seriesTitle = title.title || '';
      if (ep[1]) data.season = Number(ep[1]);
      data.episode = Number(ep[2]);
      data.title = ep[3] || title.subtitle;
    } else {
      data = new cast.media.MovieMediaMetadata();
      data.title = title.title || '';
    }
    data.subtitle = title.subtitle || '';
    data.images = [new cast.Image(new URL('poster', url).href)];
    return data;
  }

  /* What is skipped is not played. */
  function count(p) {
    var t = now();
    if (!p.ms || !p.begun || p.lost !== null || p.aim !== null) { p.seen = null; return; }
    var at = p.at();
    if (p.seen) p.played += Math.max(0, Math.min(at - p.seen.at, (t - p.seen.t) / 1000));
    p.seen = { at: at, t: t };
  }

  function tick(p) {
    if (p.done) return;
    count(p);
    if (!p.paused && p.ms && p.begun && p.lost === null && p.aim === null) {
      p.emit('timeupdate');
    }
    if (now() - p.noted >= BEAT_MS) {
      var rec = readRecord();
      if (rec && rec.stream === p.stream.stream_id && !ownedElsewhere(rec)) note(p);
    }
    if (p.followed) return;
    countSkip(p);
    if (p.wait && !p.changing && p.wait.until !== null && now() >= p.wait.until) waitOver(p);
    else keepPlace(p);
  }

  /* An intro or credits it stands in, until a second before their end. */
  function markerAt(p, t) {
    var m = ((p.keep && p.keep.markers) || []).filter(function (x) { return x.start_s <= t; }).pop();
    return m && t < m.end_s - 1 ? m : null;
  }

  /* As the player: not the credits that end the title, the next episode's wait is for those. */
  function countsDown(p, m) {
    return m.kind === 'intro' || !(m.final || (p.duration > 0 && m.end_s >= p.duration - 1));
  }

  /* With no player to do it, the skip the person asked for; on the TV's own time, so a pause
     holds it. One too short for a count of 2 is left to a press. */
  function countSkip(p) {
    if (!p.ms || !p.begun || p.lost !== null || p.aim !== null || p.wait || p.changing) return;
    var t = p.at();
    var m = p.keep && p.keep.auto_skip === true ? markerAt(p, t) : null;
    if (!m || m.kept || !countsDown(p, m)) {
      if (p.skip) { p.skip = null; tell(); }
      return;
    }
    if (!p.skip || p.skip.marker !== m) {
      var n = Math.min(SKIP_COUNT_S, Math.floor(m.end_s - 1.5 - t));
      p.skip = n < 2 ? null : { marker: m, from: t, n: n };
      if (p.skip) tell();
      return;
    }
    var before = skipIn(p);
    if (t - p.skip.from < p.skip.n) {
      if (skipIn(p) !== before) tell();
      return;
    }
    keepMarker(p);
    p.media.currentTime = m.end_s;
  }

  function skipIn(p) { return p.skip ? Math.max(0, Math.ceil(p.skip.n - (p.at() - p.skip.from))) : null; }

  /* Skipped, or kept by a press: it is not counted down again. */
  function keepMarker(p) {
    p.skip.marker.kept = true;
    p.skip = null;
    noteKept(p);
    tell();
  }

  /* Over here: nothing more is said of it. */
  function drop(p, kept) {
    p.at();
    p.done = true;
    safely(p.detach);
    safely(p.leaveSession);
    Object.keys(p.timers).forEach(function (name) {
      clearTimeout(p.timers[name]);
      clearInterval(p.timers[name]);
    });
    if (!kept) forget(p.stream.stream_id);
    if (current === p) current = null;
  }

  /* It ended by itself, or by another's hand. */
  function goneBy(p, reason, end) {
    var followed = p.followed;
    var ms = p.ms;
    var atEnd = p.wait;
    var last = !followed && p.mine ? Object.assign({}, describe(p), { reason: reason }) : null;
    drop(p);
    if (last) ended = last;
    if (end) endOn(p.session, ms, p.lost);
    if (followed) p.gone.forEach(function (fn) { fn(reason); });
    else if (!atEnd) stopOnServer(p.stream.stream_id, body(p));
    changed(last);
  }

  /* Nothing of `ms` plays on the TV any more. The session is left to a start that waits on it. */
  function endOn(session, ms, lost) {
    if (lost !== null) return;
    if (pending) opened = session;
    safely(function () {
      if (!pending) session.endSession(true);
      else if (ms) ms.stop(null, function () {}, function () {});
    });
  }

  /* End it on the TV; `told` where the server has been told to stop it already. */
  function finish(p, told) {
    if (p.done) return Promise.resolve();
    var ms = p.ms;
    var lost = p.lost;
    var at = body(p);
    drop(p);
    endOn(p.session, ms, lost);
    /* A TV that is lost cannot be told to end: only the stream's end on the server stops it. */
    if (lost !== null && !told) stopOnServer(p.stream.stream_id, at);
    changed();
    return Promise.resolve();
  }

  /* ---- sessions ------------------------------------------------------------ */

  function onSession(e) {
    var states = global.cast.framework.SessionState;
    var p = current;
    changed();
    if (!p && e.sessionState === states.SESSION_RESUMED) keepHere(true);
    if (!p || !e.session || e.session.getSessionId() !== p.session.getSessionId()) return;
    if (e.sessionState === states.SESSION_ENDED) {
      if (e.session.getSessionObj().status === global.chrome.cast.SessionStatus.DISCONNECTED) lose(p);
      else goneBy(p, 'stopped');
    } else if (e.sessionState === states.SESSION_RESUMED && p.lost !== null) {
      find(p, e.session);
    }
  }

  function lose(p) {
    clearTimeout(p.timers.lost);
    var quiet = p.quiet;
    p.quiet = false;
    if (p.lost === null) {
      p.at();
      p.lost = now();
      p.aim = p.asked = null;
      p.was = '';
      p.ready = 1;
      p.emit('waiting');
    } else if (quiet) {
      p.emit('waiting');
    }
    p.timers.lost = setTimeout(function () { goneBy(p, 'lost'); }, LOST_MS);
  }

  /* The TV is back. Until it names what it has it may play on all the same. */
  function find(p, session) {
    clearTimeout(p.timers.lost);
    if (session !== p.session) p.join(session);
    if (!mediaOn(session).length) {
      if (!p.quiet) {
        p.quiet = true;
        p.emit('waiting');
      }
      p.timers.lost = setTimeout(function () {
        var followed = p.followed;
        drop(p);
        if (followed) p.gone.forEach(function (fn) { fn('silent'); });
        changed();
      }, SILENT_MS);
      return;
    }
    p.lost = null;
    p.quiet = false;
    p.detach();
    var ms = mediaOf(session, p.stream);
    if (!ms) {
      goneBy(p, session.getMediaSession() ? 'taken' : 'stopped');
      return;
    }
    p.attach(ms);
    p.update();
    changed();
  }

  global.addEventListener('online', function () {
    if (current && current.lost !== null) global.chrome.cast.requestSessionById(current.session.getSessionId());
  });

  /* The session a record names and the media there, once this page has joined it and the TV has
     named what it has; null where it is not joined, or does not, in time. */
  function waitForTv(rec) {
    return new Promise(function (resolve) {
      var framework = global.cast.framework;
      var type = framework.CastContextEventType.SESSION_STATE_CHANGED;
      var heard = null;
      var timer;
      function wait() {
        clearTimeout(timer);
        timer = setTimeout(function () { over(null); }, REJOIN_WAIT_MS);
      }
      function over(found) {
        clearTimeout(timer);
        context.removeEventListener(type, look);
        if (heard) heard.removeEventListener(framework.SessionEventType.MEDIA_SESSION, look);
        resolve(found);
      }
      function look() {
        var session = context.getCurrentSession();
        if (!session || session.getSessionId() !== rec.session) return;
        if (mediaOn(session).length || rec.wait || rec.ended) {
          over({ session: session, ms: mediaOf(session, { stream_id: rec.stream }) });
        } else if (heard !== session) {
          heard = session;
          session.addEventListener(framework.SessionEventType.MEDIA_SESSION, look);
          wait();
        }
      }
      wait();
      context.addEventListener(type, look);
      look();
    });
  }

  var rejoining = null;

  /* The play a record names, as the TV has it now; null where it is over. Rejects where the TV
     could not be found, which may be playing it still. */
  function rejoin(followed) {
    if (current) return Promise.resolve(current);
    if (rejoining) return rejoining;
    var rec = readRecord();
    if (!rec || ownedElsewhere(rec)) return Promise.resolve(null);
    var mine = rejoining = loadSdk().then(function () {
      return waitForTv(rec);
    }).then(function (found) {
      if (!found) throw refusal('lost');
      if (current) return current;
      var last = readRecord();
      if (!last) {
        /* The person plays it here meanwhile, or nobody is signed in who may know of it. */
        if (released === rec.stream && found.ms && !found.ms.idleReason) endOn(found.session, found.ms, null);
        return null;
      }
      /* Another page has gone on with it meanwhile. */
      if (last.stream !== rec.stream || ownedElsewhere(last)) return null;
      return takeUp(last, found.session, found.ms, followed);
    }).catch(function () {
      miss(rec.stream);
      throw refusal('lost');
    });
    var done = function () { rejoining = null; };
    mine.then(done, done);
    return mine;
  }

  function miss(id) {
    var rec = readRecord();
    if (rec && rec.stream === id) store(RECORD, Object.assign(rec, { misses: (rec.misses || 0) + 1 }));
  }

  function takeUp(rec, session, ms, followed) {
    var kept = readKept(rec.stream);
    var plays = !!ms && !ms.idleReason;
    var other = !plays && session.getMediaSession();
    var end = !!ms && ms.idleReason === global.chrome.cast.media.IdleReason.FINISHED && ms.media.duration;
    /* At the end of an episode it waits, or it ended while no page was open and something follows. */
    var waits = !plays && !other && kept.keep && kept.keep.next && (rec.wait || end && { kind: 'upnext', until: null });
    if (!plays && !waits) {
      /* The page that has it knows better. */
      if (livesElsewhere(rec)) return null;
      forget(rec.stream);
      /* A session that plays nothing is no TV to play on unasked. */
      if (!other && mediaOn(session).length) endOn(session, null, null);
      /* It ended while no page was open: where it was last, unless the TV says it played to the end. */
      stopOnServer(rec.stream, { position_s: end || tenths(typeof rec.saved === 'number' ? rec.saved : rec.place), played_s: Math.round(rec.played || 0) });
      return null;
    }
    var said = plays && ms.media.metadata || {};
    var p = makePlay(session, kept.title || { rating_key: rec.key, title: said.seriesTitle || said.title || '', subtitle: said.subtitle || '' }, followed);
    // The address the TV says it plays is the one it was sent, which names its subtitle tracks.
    p.stream = { stream_id: rec.stream, url: plays ? ms.media.contentId : undefined, until: rec.until };
    p.keep = kept.keep || null;
    p.played = Number(rec.played) || 0;
    p.auto = Number(rec.auto) || 0;
    if (typeof rec.saved === 'number') p.savedAt = rec.saved;
    p.cut = !!rec.busy;
    ended = null;
    current = p;
    if (waits) {
      p.place = p.duration = rec.wait ? rec.place : end;
      p.paused = p.ended = p.mine = true;
      p.silent = !mediaOn(session).length;
      /* A count that ran out with no page open begins nothing. */
      var stale = waits.kind === 'upnext' && now() - waits.until > COUNT_OLD_MS;
      p.wait = stale ? { kind: 'upnext', until: null } : waits;
      if (!rec.wait) p.endSaved = stopOnServer(rec.stream, body(p));
    } else {
      p.duration = ms.media.duration || 0;
      p.place = safely(function () { return ms.getEstimatedTime(); }, Number(rec.place) || 0);
      /* It has played there while no page was open. */
      if (p.place > (Number(rec.place) || 0) + MOVED_S) p.savedAt = null;
      p.paused = ms.playerState === global.chrome.cast.media.PlayerState.PAUSED;
      p.begun = true;
      p.attach(ms);
      p.update();
      if (p.done) return null;
    }
    note(p);
    changed();
    return p;
  }

  /* ---- keeping the place where no player does -------------------------------- */

  function tenths(s) { return Math.round((s || 0) * 10) / 10; }

  function body(p) {
    return {
      position_s: tenths(p.savedAt === null ? p.at() : p.savedAt),
      played_s: Math.round(p.played),
    };
  }

  function stopOnServer(id, at) {
    /* Where it is not told the server drops it when nothing asks for it. */
    return limited(STOP_WAIT_MS, function (signal) {
      return MM.api.post('/api/watch/stream/' + encodeURIComponent(id) + '/stop', at, { signal: signal });
    }).then(function () { return true; }, function () { return false; });
  }

  /* `ask` with a signal that ends it after `ms`. */
  function limited(ms, ask) {
    var abort = new AbortController();
    var timer = setTimeout(function () { abort.abort(); }, ms);
    var over = function () { clearTimeout(timer); };
    var asked = ask(abort.signal);
    asked.then(over, over);
    return asked;
  }

  function keepPlace(p) {
    if (p.saving || p.lost !== null || p.changing || !p.ms) return;
    var due = 0;
    if (p.saved && p.saved.paused === p.paused) due = p.paused ? KEEP_ALIVE_MS : SAVE_MS;
    /* Moved while paused: nothing else would save it for a minute. */
    if (p.paused && p.saved && Math.abs(p.at() - p.saved.at) > MOVED_S) due = 0;
    if (!p.saved || now() - p.saved.t >= due) savePlace(p);
  }

  function savePlace(p) {
    var id = p.stream.stream_id;
    p.saving = true;
    p.saved = { t: now(), paused: p.paused, at: p.at() };
    MM.api.post('/api/watch/progress', Object.assign({ stream_id: id }, body(p))).then(function () {
      p.saving = false;
      if (id === p.stream.stream_id) p.cut = false;
      if (p.done || p.mine) return;
      p.mine = true;
      changed();
    }, function (err) {
      p.saving = false;
      if (!err || err.status !== 410 || p.followed || p.done || p.changing || id !== p.stream.stream_id) return;
      /* A page that was left as it put another stream on the TV: it is opened again. So is one
         mediaman lost as it restarted, or ended after a long pause, once. Else another start took
         its place, or somebody stopped it, and the TV cannot go on with it. */
      if (p.cut) reopen(p);
      else if (err.error !== 'replaced' && !stoppedOnPurpose(err) && now() - p.revived >= REVIVE_MS) revive(p);
      else goneBy(p, 'stopped', true);
    });
  }

  /* ---- going on with it where no player does ----------------------------------- */

  /* What it has come to, as a page without a player shows it. */
  var ended = null;

  function describe(p) {
    var keep = p.keep || {};
    var given = keep.given || {};
    var shows = tracked(p);
    var line = p.title.subtitle || '';
    /* As the player names an episode; of a film the line is its year. */
    var ep = episodeOf(line);
    var state = p.paused ? 'paused' : 'playing';
    if (p.wait) state = p.wait.kind;
    else if (p.changing || !p.ms || !p.begun) state = 'loading';
    else if (p.ready < 4 && p.lost === null) state = 'buffering';
    return {
      id: p.stream.stream_id,
      name: nameOf(p),
      rating_key: p.title.rating_key,
      title: p.title.title,
      subtitle: line,
      season: ep && ep[1] ? Number(ep[1]) : null,
      episode: ep ? Number(ep[2]) : null,
      episode_title: ep ? ep[3] || '' : null,
      position_s: p.at(),
      duration_s: p.duration,
      paused: p.paused,
      lost: p.lost !== null,
      state: state,
      volume: p.media.volume,
      muted: p.media.muted,
      can_volume: p.media.canVolume,
      markers: keep.markers || [],
      chapters: keep.chapters || [],
      quality: keep.quality || 'auto',
      subtitle_id: keep.subtitle || given.subtitle || null,
      subtitle_tracks: given.subtitle_tracks || [],
      text_subtitles: shows.text_subtitles,
      subtitle_burned: shows.subtitle_burned,
      audio_id: given.audio || null,
      audio_tracks: given.audio_tracks || [],
      next: keep.next || null,
      /* Of an episode missing where nothing follows. */
      missing: keep.missing || null,
      previous: keep.previous || null,
      upnext_in_s: waits(p, 'upnext'),
      still_in_s: waits(p, 'still'),
      skip_in_s: skipIn(p),
    };
  }

  function waits(p, kind) {
    if (!p.wait || p.wait.kind !== kind || p.wait.until === null) return null;
    return Math.max(0, Math.ceil((p.wait.until - now()) / 1000));
  }

  function atEnd(p) {
    var autoplay = safely(function () { return global.localStorage.getItem(AUTOPLAY_KEY) !== 'false'; }, true);
    if (!p.keep || !p.keep.next) {
      goneBy(p, 'ended', true);
      return;
    }
    p.endSaved = stopOnServer(p.stream.stream_id, body(p));
    var ask = p.auto >= ASK_AFTER_EPISODES || now() - p.sign >= ASK_AFTER_MS;
    // An episode missing before the next is not passed over by itself.
    if (p.keep.next.missing) autoplay = false;
    if (autoplay && ask) p.wait = { kind: 'still', until: now() + STILL_MS };
    else p.wait = { kind: 'upnext', until: autoplay ? now() + COUNTDOWN_MS : null };
    note(p);
    changed();
  }

  function waitOver(p) {
    if (p.wait.kind === 'still') {
      goneBy(p, 'stopped', !p.silent);
      return;
    }
    p.auto++;
    goOn(p, { next: true, auto: true }).catch(function () {
      /* It waits for a press. */
      if (p.done || !p.wait) return;
      p.wait = { kind: 'upnext', until: null };
      note(p);
      tell();
    });
  }

  /* What the player's page of `key` says: its words, where it starts and what follows. */
  function readPage(key) {
    var href = '/watch/play/' + encodeURIComponent(key);
    return limited(PAGE_WAIT_MS, function (signal) {
      return fetch(href, { credentials: 'same-origin', signal: signal }).then(function (resp) {
        if (!resp.ok || resp.redirected) throw refusal('unreachable');
        return resp.text();
      });
    }).then(function (html) {
      var el = new DOMParser().parseFromString(html, 'text/html').getElementById('player');
      if (!el) throw refusal('unreachable');
      var item = JSON.parse(el.getAttribute('data-item'));
      var next = JSON.parse(el.getAttribute('data-next') || 'null');
      return {
        title: { rating_key: String(item.rating_key), title: item.title, subtitle: item.subtitle || '' },
        start_s: parseFloat(el.getAttribute('data-start-s')) || 0,
        next: next && { rating_key: next.href.split('?')[0].split('/').pop(), label: next.label, missing: next.missing },
        missing: el.getAttribute('data-missing') || null,
      };
    });
  }

  /* `burn` draws the subtitle into the picture, for a TV that cannot show it as a track. */
  function openStream(key, quality, subtitle, audio, burn) {
    var ask = { rating_key: key, quality: quality, page: me, asked_s: 0, text_tracks: !burn };
    if (subtitle) ask.subtitle = subtitle;
    if (audio) ask.audio = audio;
    return limited(START_WAIT_MS, function (signal) {
      return MM.api.post('/api/cast/stream', ask, { signal: signal });
    }).catch(function (err) {
      throw Object.assign(refusal(err && err.error || 'network_error'), { status: err && err.status || 0 });
    });
  }

  /* Put another stream on the TV: another quality or subtitle where it stands, or the next or the
     previous episode; the previous one from its start, as a paired TV's. */
  function goOn(p, change) {
    var keep = p.keep || {};
    var step = change.next ? keep.next : change.previous ? keep.previous : null;
    if (p.lost !== null || (change.next || change.previous ? !step : !!p.wait)) return Promise.reject(refusal('failed', NOT_TAKEN));
    var onlySubtitle = Object.keys(change).every(function (k) { return k === 'subtitle'; });
    var ids = onlySubtitle && p.ms && !p.changing ? tracksFor(p, change.subtitle) : null;
    if (ids) return showSubtitle(p, change.subtitle, ids);
    var asked = {
      quality: change.quality || keep.quality || 'auto',
      /* A subtitle of null asks for the person's own choice, kept on the server. */
      subtitle: 'subtitle' in change ? change.subtitle || null : keep.subtitle || null,
      audio: change.audio || keep.audio || null,
    };
    /* A track is one film's own. */
    if (step && asked.subtitle !== 'off') asked.subtitle = null;
    if (step) asked.audio = null;
    return swap(p, function (stale) {
      /* The stream is asked for while the episode's page is read, once presses settle: each
         stream asked for starts one on Plex. An episode that begins by itself had no press. */
      var page = step ? readPage(step.rating_key) : Promise.resolve(null);
      var settled = step && !change.auto ? new Promise(function (resolve) { setTimeout(resolve, PRESSES_SETTLE_MS); }) : Promise.resolve();
      var opened = settled.then(function () {
        if (stale()) throw refusal('superseded');
        return openStream(step ? String(step.rating_key) : p.title.rating_key, asked.quality, asked.subtitle, asked.audio);
      });
      var taken = false;
      return Promise.all([page, opened]).then(function (both) {
        var about = both[0];
        taken = true;
        if (about && typeof change.position_s === 'number') about.start_s = change.position_s;
        else if (about && change.previous) about.start_s = 0;
        return put(p, stale, both[1], about, asked);
      }).catch(function (err) {
        /* A stream opened for a page that never came plays nowhere. */
        if (!taken) opened.then(function (data) { stopOnServer(data.stream_id); }, function () {});
        /* What was refused may have ended the stream that plays. */
        var old = !stale() && !step && bringBack(p, stale);
        return Promise.resolve(old).then(function () { throw err; });
      });
    });
  }

  /* `go` with the play marked as changing its stream; a later change or the end makes it stale. */
  function swap(p, go) {
    var mine = ++p.changes;
    var stale = function () { return p.done || mine !== p.changes; };
    function over() {
      if (stale()) return;
      p.changing = false;
      note(p);
      changed();
    }
    p.changing = true;
    note(p);
    tell();
    var gone = go(stale);
    gone.then(over, over);
    return gone;
  }

  /* Load what the server opened; where nothing waits for it any more it is stopped there. */
  function put(p, stale, data, about, asked) {
    if (stale()) {
      stopOnServer(data.stream_id);
      return Promise.reject(refusal('superseded'));
    }
    if (about && !p.wait) stopOnServer(p.stream.stream_id, body(p));
    var next = about ? about.next : p.keep && p.keep.next || null;
    var missing = about ? about.missing : p.keep && p.keep.missing || null;
    var autoSkip = !!p.keep && p.keep.auto_skip === true;
    p.wait = null;
    p.skip = null;
    return load(p, {
      stream_id: data.stream_id,
      url: data.url,
      expires_in_s: data.expires_in_s,
      position_s: about ? about.start_s : p.at(),
      saved_s: about ? null : p.savedAt,
      duration_s: data.duration_s,
      paused: about ? false : p.paused,
      title: about ? about.title : p.title,
      text_subtitles: data.text_subtitles,
      text_subtitles_windowed: data.text_subtitles_windowed,
      subtitle: data.subtitle,
      subtitle_vtt: data.subtitle_vtt,
      subtitle_tracks: data.subtitle_tracks,
      quality: asked.quality,
      audio: asked.audio,
    }).then(function () {
      p.cut = false;
      p.mine = true;
      p.keep = {
        quality: asked.quality,
        subtitle: asked.subtitle,
        audio: asked.audio || null,
        played_s: Math.round(p.played),
        given: {
          subtitle: data.subtitle || null, subtitle_tracks: data.subtitle_tracks || [],
          audio: data.audio || null, audio_tracks: data.audio_tracks || [],
        },
        markers: data.markers || [],
        chapters: data.chapters || [],
        next: next,
        missing: missing,
        previous: data.previous || null,
        auto_skip: autoSkip,
      };
      noteKept(p);
    }, function (err) {
      /* The TV has let go of the one before. */
      if (stale()) stopOnServer(data.stream_id);
      else goneBy(p, 'stopped', true);
      throw err;
    });
  }

  /* The stream that played is opened again where it is gone. */
  function bringBack(p, stale) {
    return MM.api.post('/api/watch/progress', Object.assign({ stream_id: p.stream.stream_id }, body(p))).then(function () {
      return !p.ms;
    }, function (err) {
      return !p.ms || !!err && err.status === 410;
    }).then(function (over) {
      return over && !stale() ? openAgain(p, stale) : undefined;
    });
  }

  /* Until `until`, a mediaman that does not answer, as while it restarts, is asked again. */
  function openAgain(p, stale, until) {
    var keep = p.keep || {};
    var asked = { quality: keep.quality || 'auto', subtitle: keep.subtitle || null, audio: keep.audio || null };
    function open() {
      return openStream(p.title.rating_key, asked.quality, asked.subtitle, asked.audio).catch(function (err) {
        var down = err.code === 'network_error' || err.code === 'unreachable' || err.status >= 500;
        if (stale() || !down || !(now() + REVIVE_EVERY_MS < until)) throw err;
        return new Promise(function (resolve) { p.timers.revive = setTimeout(resolve, REVIVE_EVERY_MS); }).then(open);
      });
    }
    return open().then(function (data) {
      return put(p, stale, data, null, asked);
    }).catch(function () {
      if (!stale()) goneBy(p, 'stopped', true);
    });
  }

  function reopen(p) {
    swap(p, function (stale) { return openAgain(p, stale); });
  }

  function stoppedOnPurpose(err) { return !!err && !!err.data && err.data.reason === 'stopped'; }

  /* The TV lost the stream: mediaman restarted, or ended it after a long pause. It is opened again
     where it stood, once, unless the server says somebody stopped it. */
  function revive(p) {
    var id = p.stream.stream_id;
    p.revived = now();
    swap(p, function (stale) {
      return limited(STOP_WAIT_MS, function (signal) {
        return MM.api.post('/api/watch/progress', Object.assign({ stream_id: id }, body(p)), { signal: signal });
      }).then(function () {}, function (err) {
        if (stoppedOnPurpose(err)) throw err;
      }).then(function () {
        return stale() ? undefined : openAgain(p, stale, p.revived + REVIVE_MS);
      }, function () {
        if (!stale()) goneBy(p, 'stopped', true);
      });
    });
  }

  /* No player of this page follows what plays. */
  var keeps = supported && !document.getElementById('player');

  /* `told`: there is a sign of the TV, or a press. */
  function keepHere(told) {
    // What is stored is read once the panel no longer holds Google's script back, not before.
    var rec = !barred() && keeps && !current && readRecord();
    if (rec && (told || !(rec.misses >= MISSES))) rejoin(false).catch(function () { /* It is looked for again later. */ });
  }

  /* ---- coming and going -------------------------------------------------------- */

  global.addEventListener('pagehide', function () {
    var p = current;
    if (!p) return;
    count(p);
    if (!p.followed && p.mine && p.ms && p.lost === null && !p.changing && global.navigator.sendBeacon) {
      global.navigator.sendBeacon('/api/watch/progress', new Blob([
        JSON.stringify(Object.assign({ stream_id: p.stream.stream_id }, body(p))),
      ], { type: 'application/json' }));
    }
    note(p, true);
  });

  /* What it knew of the TV is old. */
  global.addEventListener('pageshow', function (e) {
    if (e.persisted && current) global.location.reload();
  });

  global.addEventListener('storage', function (e) {
    if (e.key !== RECORD) return;
    var told = safely(function () { return JSON.parse(e.newValue); }, null);
    var rec = readRecord();
    var p = current;
    /* Another page's player ends the count. */
    if (p && p.wait && rec && rec.wait && rec.stream === p.stream.stream_id) p.wait = rec.wait;
    if (told && told.released) {
      /* Another page plays it there after all. */
      released = told.released;
      if (p && p.stream.stream_id === released) goneBy(p, 'stopped', true);
    } else if (p && !p.followed && rec && rec.owner && rec.owner !== me) {
      drop(p, true);
      changed();
    } else if (p && !rec) {
      /* Somebody signs out: what the TV plays is left to it. */
      letGo(p);
    } else if (!p && rec && !rec.owner && !document.hidden) {
      keepHere();
    }
  });

  function letGo(p) {
    drop(p, true);
    if (p.followed) p.gone.forEach(function (fn) { fn('stopped'); });
    changed();
  }

  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) keepHere();
  });

  /* ---- a way of Play on --------------------------------------------------------- */

  var starts = 0;
  var pending = 0;
  /* A session opened for a start that plays nothing yet. */
  var opened = null;

  /* The session a start may go to without a choice: one that plays, or waits for, this page's own. */
  function ownSession() {
    var session = context && safely(function () { return context.getCurrentSession(); }, null);
    if (!session) return null;
    return current && current.lost === null && current.session === session || opened === session ? session : null;
  }

  function start(what) {
    pending++;
    return (context ? choose() : loadSdk().then(choose)).then(function (session) {
      var mine = ++starts;
      return what.open().then(function (stream) {
        if (mine !== starts) throw refusal('superseded');
        return begin(session, what, stream);
      });
    }).then(function (face) {
      pending--;
      opened = null;
      return face;
    }, function (err) {
      pending--;
      if (opened && !pending) {
        /* Nothing plays on what was opened for it. */
        opened.endSession(true);
        opened = null;
      }
      throw err;
    });
  }

  /* The session to play on: this page's own, or the one chosen in the browser's list. */
  function choose() {
    var own = ownSession();
    if (own) return Promise.resolve(own);
    var before = safely(function () { return context.getCurrentSession().getSessionId(); }, null);
    var chosen;
    try {
      chosen = context.requestSession();
    } catch (err) {
      chosen = Promise.reject(err);
    }
    return chosen.then(function () {
      var session = context.getCurrentSession();
      if (!session) throw refusal('failed', NOT_REACHED);
      if (session.getSessionId() !== before) opened = session;
      return session;
    }, function (err) {
      if (err === global.chrome.cast.ErrorCode.CANCEL) throw refusal('cancelled');
      throw refusal('failed', NOT_REACHED);
    });
  }

  function begin(session, what, stream) {
    var before = current;
    if (before) {
      drop(before);
      /* The TV's picture is about to change: the one before it keeps its place. */
      if (!before.followed && !before.wait) stopOnServer(before.stream.stream_id, body(before));
    }
    var p = makePlay(session, stream.title || what.title, true);
    p.own = true;
    ended = null;
    current = p;
    return load(p, stream).then(function () {
      return p.face;
    }, function (err) {
      drop(p);
      changed();
      throw err;
    });
  }

  /* What an earlier page put on the TV, where it is the title `key`; null at once where nothing
     can be. Rejects where another page follows it, or the TV was not found in time. */
  function again(key) {
    var rec = readRecord();
    if (!rec) return null;
    if (rec.wait) {
      /* The player goes on here with what would begin there. */
      var next = (readKept(rec.stream).keep || {}).next || {};
      if (String(key) === String(rec.key) || String(key) === String(next.rating_key)) hold(rec);
      keeps = true;
      keepHere(true);
      return null;
    }
    if (key !== undefined && String(key) !== String(rec.key)) {
      keeps = true;
      keepHere(true);
      return null;
    }
    if (ownedElsewhere(rec)) return Promise.reject(refusal('elsewhere'));
    return rejoin(true).then(function (p) {
      if (!p) return null;
      p.followed = true;
      return {
        play: p.face,
        stream: {
          stream_id: p.stream.stream_id,
          position_s: p.at(),
          saved_s: p.savedAt === null ? undefined : p.savedAt,
          duration_s: p.duration,
          paused: p.paused,
          rating_key: p.title.rating_key,
          title: p.title,
          keep: Object.assign({}, p.keep, { played_s: Math.round(p.played) }),
        },
      };
    });
  }

  /* What waits at an end begins by itself no more. */
  function hold(rec) {
    store(RECORD, Object.assign(rec, { wait: { kind: 'upnext', until: null }, owner: '', beat: 0 }));
  }

  var released = null;

  /* The person plays `key` here after all: what plays on the TV is looked for no more. Returns the
     place it was at and how long ago that was, or null. */
  function release(key) {
    var rec = readRecord();
    if (!rec || String(rec.key) !== String(key)) return null;
    released = rec.stream;
    /* Told to the other pages. */
    store(RECORD, { released: rec.stream });
    forgetStored();
    return {
      position_s: tenths(rec.place),
      played_s: Math.round(rec.played || 0),
      age_s: (now() - rec.at) / 1000,
    };
  }

  /* The person has watched `key` here to its end: it waits on the TV no more. */
  function watched(key) {
    var rec = readRecord();
    var p = current;
    var next = rec && rec.wait && (readKept(rec.stream).keep || {}).next;
    if (!next || String(next.rating_key) !== String(key)) return;
    forgetStored();
    if (p && p.stream.stream_id === rec.stream) letGo(p);
  }

  if (playOn && supported) {
    playOn.register({
      id: 'cast',
      label: 'Chromecast',
      sub: 'TVs with Chromecast or Google Cast',
      icon: 'play-on-cast',
      chooser: { title: 'Chrome shows its own list now', line: 'Choose the TV there. It comes from Chrome, not from mediaman.' },
      available: available,
      looking: looking,
      /* Why pressing it would lead nowhere. */
      trouble: function () { return failed ? NO_SCRIPT : null; },
      /* Whether pressing it opens the browser's list. */
      asks: function () { return !failed && !ownSession(); },
      /* Where none was found, pressing it looks again. */
      look: function () {
        if (context && !searching && !available()) {
          search();
          changed();
        } else {
          loadSdk().catch(function () {});
        }
      },
      start: start,
      again: again,
      release: release,
      watched: watched,
    });
    /* On a player's page, where Play on is pressed; not where a play was noted, as the script
       joins what plays; nor once it failed: a press asks again. */
    if (!noted && document.getElementById('player')) {
      var preload = function () { if (!failed) loadSdk().catch(function () {}); };
      if (global.requestIdleCallback) global.requestIdleCallback(preload, { timeout: IDLE_MS });
      else setTimeout(preload, IDLE_MS);
    }
  }

  /* What plays with no player, once it is known to be this person's. */
  function kept() { return current && !current.followed && current.mine ? current : null; }

  /* Do something with it: somebody is there. */
  function pressed(fn) {
    var p = kept();
    if (!p) return undefined;
    p.sign = now();
    p.auto = 0;
    return fn(p);
  }

  /* What waits at an end then waits for a press. */
  function holdWait(p) {
    p.wait = { kind: 'upnext', until: null };
    note(p);
    tell();
  }

  function setPlaying(p, plays) {
    if (p.paused !== plays || p.wait) return;
    if (plays) quietly(p.media.play());
    else p.media.pause();
  }

  MM.castSender = {
    now: function () { return safely(function () { return kept() && describe(kept()); }, null); },
    over: function () { return ended; },
    on: function (fn) { watchers.push(fn); },
    play: function () { pressed(function (p) { setPlaying(p, true); }); },
    pause: function () {
      pressed(function (p) {
        if (p.wait && p.wait.kind === 'upnext') holdWait(p);
        else setPlaying(p, false);
      });
    },
    toggle: function () { pressed(function (p) { setPlaying(p, p.paused); }); },
    seek: function (to) { pressed(function (p) { p.media.currentTime = to; }); },
    setVolume: function (level) { pressed(function (p) { p.media.volume = level; }); },
    setMuted: function (muted) { pressed(function (p) { p.media.muted = muted; }); },
    start: function (change) {
      return pressed(function (p) { return goOn(p, change); }) || Promise.reject(refusal('failed', NOT_TAKEN));
    },
    /* A press during the count keeps the intro or credits playing. */
    keepSkip: function () { pressed(function (p) { if (p.skip) keepMarker(p); }); },
    cancel: function () {
      pressed(function (p) { if (p.wait) holdWait(p); });
    },
    stop: function () {
      var p = kept();
      if (!p) return Promise.resolve({ position_s: 0, saved: false });
      var at = body(p);
      /* Whether the end was saved is not known where the wait was taken over: it is told again. */
      var saved = p.wait && p.endSaved || stopOnServer(p.stream.stream_id, at);
      finish(p, true);
      return saved.then(function (ok) { return { position_s: at.position_s, saved: ok }; });
    },
    holds: function (key) {
      var p = current;
      if (p) return (p.followed || p.mine) && !p.wait && String(p.title.rating_key) === String(key);
      var rec = readRecord();
      return !!rec && livesElsewhere(rec) && String(rec.key) === String(key);
    },
    touched: function () { return added; },
  };

  keepHere();
})(window);
