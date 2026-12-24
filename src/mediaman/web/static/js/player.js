/**
 * player.js — the Watch player page (watch_player.html).
 *
 * Plays an HLS stream that mediaman proxies from Plex, always through
 * hls.js. Safari's own HLS player never reads the session's addresses: its
 * requests carry a different User-Agent, which fails the session check and
 * signs the person out. It plays only the address with a ticket that an
 * AirPlay TV is given, which needs no session.
 *
 * Requests:
 *   POST /api/watch/stream            {rating_key, quality, page, asked_s, airplay?, text_subtitles?} → {stream_id,
 *                                     playlist, airplay, quality, qualities, previews, markers, chapters,
 *                                     loud}
 *   GET  <playlist> and its segments  (made by hls.js; by an AirPlay TV, with the airplay address)
 *   GET  /api/watch/stream/<id>/preview/<n>  (a frame for the play bar)
 *   GET  <subtitle_vtt>?from=<s>      (a text subtitle the start left out of the picture, as WebVTT:
 *                                     the cues of a window of subtitle_window_s, or all of them)
 *   POST /api/watch/progress          {stream_id, position_s, played_s} → {loud}
 *   POST /api/watch/stream/<id>/stop  {position_s, played_s} or nothing to save (a beacon,
 *                                     or a fetch where the next episode waits for it)
 *   POST /api/watch/ratings/ask/<key>  (in the last credits or at the end, the place saved:
 *                                     whether to ask for a rating)
 *   POST /api/cast/stream             {rating_key, quality, audio, subtitle, page, asked_s, text_tracks?} → {stream_id,
 *                                     url, audio, subtitle, audio_tracks, subtitle_tracks, loud} (a stream
 *                                     for a TV; watch/play-on.js)
 *   GET  /api/watch/tracks/<key>      (whether a choice of tracks is kept for the title, and the defaults,
 *                                     with reduce_loud and loud_available)
 *   PUT  /api/account/playback        {reduce_loud} (Reduce loud sounds, kept for the person; the server
 *                                     levels the sound of each stream started after)
 *   PUT  /api/watch/tracks/<key>      {audio} or {subtitle} (kept for the title; the stream starts again
 *                                     with it), DELETE for the person's defaults again
 *   GET  /api/tvs/<id>, POST /api/tvs/<id>/commands  (what plays on a TV of the person's)
 *
 * A 410 from any stream URL means the server has dropped the stream (a
 * long pause, a restart): a new one is started at the current position,
 * which is also how a quality change works. A title plays where its person
 * last asked for it: every start says which page asks and how long ago the
 * person pressed for it there, and the server starts none asked for before
 * another page's. A 410 that says the stream was replaced by another page
 * means that the person plays the title there now: this player stops until
 * they press Play here. What answers 429 is asked again when it
 * says. If the server refuses the stream of a new quality, the quality that
 * was playing comes back.
 * Automatic steps the quality down when playback keeps stalling, and
 * slowly up again when it no longer does.
 * While a new stream replaces the old one, the last frame stays on screen.
 * A video that stops coming, with an error or in silence, is tried again until it does.
 * Whether that is mediaman not answering, when that is said and when it is back is
 * core/reach.js's to tell; nothing is said while there is picture.
 *
 * Played elsewhere, by a way of watch/play-on.js, the title goes on with this page as its
 * remote: what the way plays takes the video's place here, so that its place, its credits, the
 * question at its end and the next episode are this page's as ever. A TV with a page of its own
 * has a remote of its own (tv-remote.js): this page only says that it plays there. Either way
 * nothing of the title is started here meanwhile, since that would end it there.
 *
 * The next episode takes over in this same page, from what its own page
 * (GET /watch/play/<key>) says, so that full screen, picture in picture and
 * sound carry on. A page that is no player's is opened instead.
 */
(function () {
  'use strict';

  var root = document.getElementById('player');
  if (!root) return;

  /* The three choices of an item without media details, as rows. */
  var BASIC_IDS = { best: '1080p-8000', medium: '720p-4000', low: '480p-1500' };
  /* The best conversion Automatic starts with. */
  var AUTO_HEIGHT = 1080;
  var AUTO_KBPS = 8000;
  /* Each person's own on a device several sign in on. */
  var ME = (document.getElementById('tv-mini') || { getAttribute: function () { return ''; } }).getAttribute('data-me');
  var HLS_WORKER = root.getAttribute('data-hls-worker') || null;
  /* Seconds of played video kept behind the place: skips back and a chapter or so behind play
     from it, and a laptop or phone has the memory for it. */
  var BACK_BUFFER_S = 90;
  var QUALITY_KEY = 'mediaman.watch.quality' + (ME ? '.' + ME : '');
  var FAILED_KEY = 'mediaman.watch.failed';  // sorts of original this browser could not decode, as "sort@ms"
  var FAILED_KEPT_MS = 7 * 24 * 3600 * 1000; // a browser is updated, and may decode it then
  var VOLUME_KEY = 'mediaman.watch.volume';
  var MUTED_KEY = 'mediaman.watch.muted';
  var IDLE_MS = 3000;
  var SAVE_EVERY_MS = 10000;
  var SKIP_S = 10;
  /* The video goes where presses in quick succession lead this long after the last. */
  var LAND_MS = 250;
  var PAGE_S = 60;
  var VOLUME_STEP = 0.05;
  var NUDGE_MS = 1500;
  var AUTOPLAY_KEY = 'mediaman.watch.autoplay';
  var COUNTDOWN_S = 10;
  /* "Are you still watching?": after this many episodes that began by
     themselves, or this long without a sign of anybody. */
  var SITTING_KEY = 'mediaman.watch.sitting';
  var ASK_AFTER_EPISODES = 3;
  var ASK_AFTER_MS = 2 * 60 * 60 * 1000;
  /* How long the next episode waits for its page, and for the old stream to stop. */
  var PAGE_WAIT_MS = 15000;
  var AGAIN_MS = 2000;       // a step back not begun by then may be asked for again
  var STOP_WAIT_MS = 5000;
  /* Reached other than by playing into them, the last credits have played this long first. */
  var CREDITS_PLAYED_S = 10;
  /* Played into, they run this long before the next episode's countdown, so that the first
     names are seen and the episode is not cut off at their first frame. */
  var CREDITS_LAND_S = 4;
  /* Ones that begin earlier in the runtime than this are not believed, as on the server. */
  var CREDITS_FROM = 0.7;
  /* Where the server counts a title watched from, unless its final credits begin before. */
  var WATCHED_FROM = 0.9;
  /* What comes after them is a scene where it is longer than this. */
  var SCENE_S = 10;
  /* With this much of an episode left, what follows it is asked once more. */
  var LOOK_AGAIN_S = 180;
  /* The longest a title's end waits to hear whether to ask for a rating. */
  var RATE_WAIT_MS = 4000;
  /* A rating just given stays in sight this long. */
  var RATED_MS = 1800;
  /* Left alone this long, the question lets the page go on, or the credits. */
  var RATE_IGNORED_MS = 30000;
  /* How long a start may go without an answer: on the server, with each of its calls to
     a slow Plex at its limit, one takes up to 110 s. */
  var START_WAIT_MS = 120000;
  /* Restarts that playback must outlast before more are allowed. */
  var CALM_PLAYED_S = 30;
  var MAX_GONE_RESTARTS = 2;
  var MAX_REVERTS = 2;
  /* A lost connection is tried again with waits that double. Where mediaman answers all the while,
     that ends once there has been nothing to play for this long. */
  var LOST_FIRST_MS = 1000;
  var LOST_MAX_MS = 8000;
  var LOST_FOR_MS = 60000;
  /* And where the server refuses, or refuses and is lost by turns, for this long. */
  var NONE_FOR_MS = 2 * LOST_FOR_MS;
  /* Where the server answers but the video's loads still fail, the picture waits this long before
     the person is offered Back and Try again; the loads go on being tried under that. */
  var STUCK_MS = 15000;
  /* Under the message that the video stopped loading, from a server that answers, it is tried again
     after this long, and with nothing played since this often before the message stays for a press:
     each time it comes up it takes the focus and is said. */
  var BACK_EVERY_MS = 30000;
  var BACK_ROUNDS = 3;
  /* How long the picture waits before it is said why: a drop, and a busy server or a slow start. */
  var LOST_NOTICE_MS = 300;
  var SLOW_NOTICE_MS = 8000;
  /* A start that has brought nothing of the video for this long is said to take too long. */
  var START_SLOW_MS = 30000;
  /* Segments the server fails in a row before a start gives up on its stream, where hls.js would
     try each for half a minute. */
  var FAILS_IN_ROW = 3;
  /* A title that starts sooner than this shows neither its name nor a spinner. */
  var INTRO_AFTER_MS = 300;
  /* The longest a busy server may ask for before it is asked again. */
  var BUSY_MAX_S = 30;
  /* Automatic steps down when playback stalls twice within this much of the
     video, or once for this long. */
  var STALL_WINDOW_S = 60;
  var STALL_MS = 10000;
  /* It steps up after this much of the video without a stall; a step up that
     stalls this soon doubles the wait for the next one. */
  var UP_AFTER_S = 300;
  var UP_AFTER_MAX_S = 3600;
  var UP_TRIAL_S = 120;
  /* Not worth a new stream this close to the end. */
  var UP_LEFT_S = 120;
  /* While the pointer moves a frame preview is asked for this often, and this many are kept. */
  var FRAME_EVERY_MS = 300;
  var FRAMES_KEPT = 60;
  /* The longest the last frame stays for the first one of the new stream. */
  var SEEN_WAIT_MS = 1000;
  /* A video may be a little longer than its frames. */
  var LAST_FRAMES = 4;
  var FRAME_BACKOFF_MS = 2000;
  var FRAME_BACKOFF_MAX_MS = 30000;
  /* How close the preview may come to the edge of the window. */
  var BUBBLE_EDGE = 12;
  /* How long it shows where a key on the bar led. */
  var PEEK_MS = 1000;
  /* Cuts in the bar for chapters stay at least this many pixels apart, and from its ends; a chapter
     this near the edge of an intro or the credits is cut on that edge. */
  var GAP_APART_PX = 8;
  /* Chapter pictures: this many asked for at once, and one the server is too busy for asked again
     after a rest, a few times at most. */
  var THUMBS_AT_ONCE = 2;
  var THUMB_RETRY_MS = 2000;
  var THUMB_TRIES = 3;
  /* How close an open menu may come to the left of the window. */
  var MENU_EDGE = 12;
  var MENU_MIN_H = 132; // px: a menu's head and two rows, however short the window
  /* The cut at a band's end is this wide, as in the CSS. */
  var BAND_CUT_PX = 2;
  /* The skip button stays this long; after that it comes and goes with the controls. */
  var SKIP_SHOWN_MS = 10000;
  /* Where the person skips them by themselves, an intro or credits a scene follows count down
     this long first, as on the TV, and a press keeps them. */
  var SKIP_COUNT_S = 5;
  var MARKER_NAMES = { intro: 'Intro', credits: 'Credits' };
  var MSG_UNSUPPORTED = "This browser can’t play video here. On iPhone and iPad, iOS 17.1 or later is needed.";
  var MSG_FAILED = "Can’t play this right now.";
  var MSG_STOPPED = 'The video stopped loading.';
  var MSG_BUSY = 'The server is busy right now. Try again in a moment.';
  var NOTICE_LOST = 'The video isn’t coming. Trying again…';
  var NOTICE_BUSY = 'The server is busy. Trying again…';
  var NOTICE_STARTING = 'Still starting…';
  var MSG_START_SLOW = 'This is taking too long to start.';
  var MSG_REPLACED = 'Playing somewhere else.';
  var MSG_NEXT_UNREACHED = "Can’t reach the next episode right now.";
  var MSG_OTHER_TAB = 'This is playing on a TV from another tab.';
  var MSG_MAYBE_TV = 'This may still be playing on a TV.';
  var LOST_LINES = {
    tv: 'It may be off, asleep or away from its browser. If it comes back within 2 minutes, it carries on by itself.',
    way: 'It may be off or away from the network. If it comes back within 2 minutes, it carries on by itself.',
    quiet: 'It’s back, but hasn’t said what it plays. If it does within 10 minutes, it carries on by itself.',
  };
  var NOTE_QUALITY = 'Original sends the picture as it is where the TV can play it, else converts it. Converted is smoother on weak Wi-Fi, up to 1080p. Changing quality restarts the picture where you are.';
  /* What Automatic is, where it does not say what it plays. */
  var AUTO_SIDE = 'Adjusts to your connection';
  var NOTE_STORED = 'Original plays the file as stored, so the server does no conversion.';
  var NOTE_STORED_LEVELLED = 'Original plays the picture as stored, and levels only the sound.';
  var NOTE_NO_ORIGINAL = 'Original isn’t available for this file.';
  /* Why the server offers no Original, by what it said, where it said. */
  var NOTES_WHY = {
    start_failed: 'Original didn’t start. Playing a converted copy.',
    dolby_vision: 'Its Dolby Vision picture can’t play in this browser.',
    browser_cannot_play: 'This browser can’t play its picture as it is.',
    too_big_to_level: 'Too big to level the sound: turn off Reduce loud sounds for Original.',
    cannot_level: 'Its sound can’t be levelled as it is: turn off Reduce loud sounds for Original.',
    image_subtitles: 'Original isn’t available with these subtitles. Turn them off for Original.',
    subtitle_unreadable: 'These subtitles can’t be shown over the original picture. Turn them off for Original.',
    plex_converts: 'Plex converts this file, so Original isn’t available.',
  };
  /* What the Original row says, by what the server said of it, where this browser cannot show its picture. */
  var ROW_WHY = {
    dolby_vision: 'Dolby Vision 5 · this browser can’t show it',
    browser_cannot_play: 'This browser can’t show its picture',
  };
  /* The row's reason for a file nothing can play. */
  var CANNOT_ROW = { unplayable_dolby_vision_5: 'dolby_vision' };
  /* Why a start was not the original, where nothing fell back: the person has it in their own
     hands, or it was never tried here, which its row says. */
  var KEPT_WHY = {
    too_big_to_level: 1, cannot_level: 1, image_subtitles: 1, subtitle_unreadable: 1, no_details: 1,
    browser_cannot_play: 1, dolby_vision: 1,
  };
  var NOTE_NEITHER = 'The original didn’t play here, and neither did a converted copy.';
  /* What the quality menu says where no start of the title can play, by what the server said. */
  var NOTES_CANNOT = {
    unplayable_dolby_vision_5: 'Its Dolby Vision picture can’t play in this browser, and Plex can’t convert it.',
    unplayable: 'Plex can’t play this file.',
  };
  var CAST_URL = '/api/cast/stream';
  /* What a TV can be given, as rows of the quality menu; a Chromecast is never given the original. */
  var TV_ROWS = [
    { id: 'original', kind: 'original', label: 'Original', detail: 'As it is' },
    { id: 'auto', kind: 'auto', label: 'Automatic', detail: 'Up to 1080p' },
    { id: 'best', kind: 'convert', label: '1080p', detail: '8 Mbps', height: 1080, bitrate_kbps: 8000 },
    { id: 'medium', kind: 'convert', label: '720p', detail: '4 Mbps', height: 720, bitrate_kbps: 4000 },
    { id: 'low', kind: 'convert', label: '480p', detail: '1.5 Mbps', height: 480, bitrate_kbps: 1500 },
  ];
  var LOOK_WAIT_MS = 1500;
  var AGAIN_WAIT_MS = 4000;
  var PLACE_AGE_S = 90;
  var KEEP_EVERY_MS = 60000;
  var TV_EVERY_MS = 5000;
  var TV_BEGINS_MS = 1000;
  var TV_HIDDEN_MS = 30000;
  var TV_BACK_MS = 30000;    // a TV whose play mediaman lost in a restart picks it up by itself within
  /* A TV that lets go of the title pauses it first, just before it says so. */
  var LET_GO_MS = 5000;
  var MSG_NEXT_UNKNOWN = "Can’t find the next episode right now.";
  /* Start failures by the server's error code; `retry` is whether Try again can help. */
  var START_ERRORS = {
    unreachable: { text: "Can’t reach Plex right now.", retry: true },
    not_found: { text: 'No longer available.', retry: false },
    not_set_up: { text: "Plex isn’t set up yet.", retry: false },
    too_many_streams: { text: 'You have too many videos playing. Close one and try again.', retry: true },
    rate_limited: { text: 'Too many tries. Wait a moment and try again.', retry: true },
    another_title: { text: MM.anotherCopy.WRONG_TITLE.line, retry: false },
    /* Said by the card of another copy, for whatever the cause. */
    unplayable: { retry: false },
  };
  /* Only a fault of the server's or of its answer is worth one more try. */
  var RETRY_STATUS = { 0: 1, 500: 1, 502: 1, 504: 1 };

  function readJSON(el, name) {
    try { return JSON.parse(el.getAttribute(name) || 'null'); } catch (e) { return null; }
  }

  /* What a player page says about its video, from its #player element. */
  var item;
  var rows;                  // the qualities its menu offers, best first
  var next;
  var nextUnknown;           // Plex could not say whether an episode follows
  var nextPending;           // the page left what follows to be asked for apart
  var nextMissing;           // the words for an episode missing where nothing follows
  var nextUnsure;            // whether an episode is missing could not be told
  var backHref;
  var cameFrom;              // the page the history's last entry holds, when it opened the player
  var showHref;
  var startS;
  var placeS;                // the place last known to be saved by other than this tab

  function readPage(el) {
    item = readJSON(el, 'data-item') || {};
    rows = readJSON(el, 'data-qualities') || [];
    offered = null;
    cannotWhy = null;
    originalWhy = null;
    originalFailed = null;
    copiedKind = null;
    backHref = el.getAttribute('data-back-href') || '/';
    showHref = el.getAttribute('data-show-href') || '';
    startS = parseFloat(el.getAttribute('data-start-s')) || 0;
    placeS = parseFloat(el.getAttribute('data-place-s'));
    readNext(el);
  }

  function readNext(el) {
    var state = el.getAttribute('data-next-state');
    next = readJSON(el, 'data-next');
    nextPending = state === 'pending';
    nextUnknown = state === 'unknown' || nextPending;
    nextMissing = el.getAttribute('data-missing') || null;
    nextUnsure = el.hasAttribute('data-unsure');
  }

  /* The player's page at `href` with what follows it: 'only' that, or 'later' without it. */
  function withNext(href, part) {
    var at = href.split('#')[0];
    return at + (at.indexOf('?') < 0 ? '?' : '&') + 'next=' + part;
  }

  readPage(root);

  var video = root.querySelector('video.player-video');
  var local = video;

  /* What is heard of the video, wherever it plays. */
  var heard = [];
  function onVideo(name, fn) {
    heard.push([name, fn]);
    video.addEventListener(name, fn);
  }

  function useVideo(incoming) {
    heard.forEach(function (h) { video.removeEventListener(h[0], h[1]); });
    video = incoming;
    heard.forEach(function (h) { video.addEventListener(h[0], h[1]); });
  }

  var hold = root.querySelector('[data-hold]');
  var q = function (sel) { return root.querySelector(sel); };
  var els = {
    play: q('[data-play]'),
    back10: q('[data-back10]'),
    fwd10: q('[data-fwd10]'),
    mute: q('[data-mute]'),
    volume: q('[data-volume]'),
    seek: q('[data-seek]'),
    played: q('[data-played]'),
    buffered: q('[data-buffered]'),
    thumb: q('[data-thumb]'),
    seekHover: q('[data-seek-hover]'),
    bubble: q('[data-bubble]'),
    marks: q('[data-marks]'),
    chapters: q('[data-chapters]'),
    chapterBtn: q('[data-chapter-btn]'),
    chapterName: q('[data-chapter-name]'),
    chapterMenu: q('[data-chapter-menu]'),
    bubbleText: q('[data-bubble-text]'),
    bubbleTitle: q('[data-bubble-title]'),
    bubbleTime: q('[data-bubble-time]'),
    frame: q('[data-frame]'),
    frameImg: q('[data-frame-img]'),
    elapsed: q('[data-elapsed]'),
    remaining: q('[data-remaining]'),
    skip: q('[data-skip]'),
    skipText: q('[data-skip-text]'),
    skipFill: q('[data-skip-fill]'),
    qualityBtn: q('[data-quality-btn]'),
    qualityMenu: q('[data-quality-menu]'),
    fullscreen: q('[data-fullscreen]'),
    pip: q('[data-pip]'),
    keys: q('[data-keys]'),
    upnextStatus: q('[data-upnext-status]'),
    rate: q('[data-rate]'),
    rateTitle: q('[data-rate-title]'),
    rateLevel: q('[data-rate-level]'),
    rateSet: q('[data-rate-set]'),
    rateStatus: q('[data-rate-status]'),
    ask: q('[data-ask]'),
    lost: q('[data-lost]'),
    playOn: q('[data-play-on]'),
    away: q('[data-away]'),
    awayOn: q('[data-away-on]'),
    awayHint: q('[data-away-hint]'),
    awayEnd: q('[data-away-end]'),
    bring: q('[data-bring]'),
    stopAway: q('[data-stop-away]'),
    openRemote: q('[data-open-remote]'),
    noVolume: q('[data-no-volume]'),
    tracks: q('[data-tracks]'),
    tracksTop: q('[data-tracks-top]'),
    leaveCard: q('[data-leave-card]'),
    bottom: q('.player-bottom'),
    message: q('[data-message]'),
    messageLine: q('[data-message-line]'),
    messageActs: q('[data-message-acts]'),
    messageText: q('[data-message-text]'),
    messageBack: q('[data-message]').querySelector('a'),
    retry: q('[data-retry]'),
  };

  video.playsInline = true;

  /* ---- coming and going ------------------------------------------------ */

  var reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

  function shown(el) { return !el.hidden && !el.classList.contains('is-leaving'); }

  function show(el) {
    el.classList.remove('is-leaving');
    el.inert = false;
    el.hidden = false;
  }

  function hide(el) {
    show(el);
    el.hidden = true;
  }

  /* Out of reach at once; it hides when its exit has played. */
  function leave(el) {
    if (!shown(el)) return;
    if (reducedMotion.matches) {
      el.hidden = true;
      return;
    }
    el.inert = true;
    el.classList.add('is-leaving');
  }

  ['animationend', 'animationcancel'].forEach(function (name) {
    root.addEventListener(name, function (e) {
      /* Shown again meanwhile, it stays: that too cuts its exit short. */
      if (e.animationName === 'player-drop' && e.target.classList.contains('is-leaving')) hide(e.target);
    });
  });

  /* ---- state ---------------------------------------------------------- */

  var hls = null;
  var streamId = null;
  var generation = 0;        // bumps on every new stream; stale replies are dropped
  var starting = false;
  /* This page's name among the person's players. No secret: it opens nothing. */
  var pageId = Array.prototype.map.call(window.crypto.getRandomValues(new Uint8Array(12)), function (b) {
    return (b < 16 ? '0' : '') + b.toString(16);
  }).join('');
  var pressedAt = Date.now(); // when the person last pressed for the video here
  function pressedPlay() { pressedAt = Date.now(); }
  var noneSince = null;      // the first refusal since a request was taken, with nothing left to play
  var stalled = false;       // the buffer ran dry and playback has not gone on since
  var startedAt = null;      // when the stream that has not played yet was asked for
  var waitingSince = null;   // when the picture began to wait
  var bytesAt = -Infinity;   // when a segment last brought any
  var failsInRow = 0;        // segments of the stream the server failed since one last came
  var switching = false;     // the next episode's page is on its way
  var swapping = false;      // the old stream is torn down; its pause event is not the person's
  var dragging = false;
  var countdownTimer = null; // runs while the next-episode card counts down
  var upnextHeld = false;    // a Pause held that count: the card waits for Play, or the key again
  var quality = readSetting(QUALITY_KEY) || 'original';   // the person's choice
  var offered = null;        // whether the last start offered the title's original; null before one said
  var cannotWhy = null;      // the server's code when no start of the title can play, else null
  var originalWhy = null;    // why the last start offered no original, where the person can change it
  var copiedKind = null;     // the sort of video an original sent as this browser decodes it is
  var originalFailed = null; // the sort of the title's original, kept as one this browser did not play
  var playOn = MM.playOn;    // the sheet, where the page has it
  var away = null;           // {way, play} while a way plays the title, {tv} while a TV does
  var attempt = null;        // a start elsewhere by a way: {way, wanted, opened}
  var goneFrom = null;       // {name} of what it played on, while the page says that this is over
  var lostShown = false;     // the page says that what it plays on does not answer
  var lostLine = '';         // and why it may still carry on
  var holding = null;        // {way, told, heard} while it is not known whether it plays elsewhere
  var here = null;           // what this device goes on with: {rows, quality, override}
  var subtitle = null;       // what the TV is asked for: 'off', a track, or null for the person's choice
  var subtitleGood = null;   // what it was last given
  var audio = null;          // the same of the audio
  var audioGood = null;
  var given = null;          // the tracks it can be given and has, as its start said
  var tracks = null;         // the title's tracks and those that play, as the last start said (watch/tracks.js)
  var signsOffFor = null;    // the title whose burned signs and songs Original turned off, for this play
  var askedTracks = null;    // the title whose kept choice and defaults were asked for
  var trackSwitch = null;    // a change of tracks on its way: {what, before, want}
  var trackHold = false;     // the picture is held for it: the play button stays as it was
  var trackNotice = null;    // what it says once the stream with the new tracks plays
  var pausedHere = false;    // the pause to come is the person's
  var pausedThereAt = -Infinity;
  var autoplay = readSetting(AUTOPLAY_KEY) !== 'false';

  /* What belongs to the video being watched; resetVideo sets every one. */
  var pendingStart;          // where the stream will start, until the video has loaded
  var aimS;                  // where presses have led, until the video is sent there
  var wantPlaying;
  var hasPlayed;
  var playedS;
  var savedAs;               // the last save the server took, to make none twice
  var sent;                  // the places this tab has sent to be saved
  var anew;                  // where it ended, while it has yet to play from its start again, or null
  var lastTime;
  var override;              // the quality to ask for in place of the choice, or null
  var good;                  // the choice and override that last played, or the video started with
  var streamChoice;          // those of the stream now loading or playing
  var playing;               // the quality the server says that stream has
  var streamPlayed;
  var measured;              // whether a segment of the stream now loading came, so hls.js has measured the line
  var originalPlayed;
  var swapNotice;            // toast to show once the stream that takes over plays
  var swapInfo = false;      // whether that toast only tells, where it is not an error
  var leftSaid = false;      // whether this play was said to have left the original already
  var rolling;               // playback has moved since the last start, seek or stall
  var autoTop;               // the best quality Automatic may step up to
  var stalls;
  var stalledAt;             // the three below are in seconds played, not wall time
  var steppedAt;
  var steppedUpAt;
  var upAfter;
  var previews;              // {interval_s, count} of this stream's frames, or null
  var frames;                // object URLs of the frames kept, by number
  var frameOrder;            // their numbers, the one shown last at the end
  var missing;               // the numbers this stream has none for
  var missingInRow;
  var markers;               // the intro and the credits, as {kind, start_s, end_s, final}
  var chapters;              // {title, start_s, end_s, has_thumb}, in order
  var chapterShown;          // the one the chapters button names
  var thumbs;                // the picture of each chapter: {url}, {tries} meanwhile, or {none}
  var thumbQueue;            // the numbers of the chapters whose picture is to be asked for
  var thumbsBusy = 0;
  var thumbsSeen = null;     // what watches the menu for rows that come into view
  var skipMarker;            // the marker the skip button now offers to skip, or null
  var skipCount = null;      // {from, n}: where in the marker its count began, and of how many seconds
  var autoSkip = false;      // the person skips intros and credits by themselves
  var creditsOffered;        // the next episode's card has come in this pass through the last credits
  var creditsRun;            // of this pass: {s, due} played of the last credits, and whether the card is due
  var troubleAtPlayed;
  var mediaRecoverUsed;
  var fatalRestartUsed;
  var goneRestarts;
  var reverts;
  var question;              // of a rating: see askOnce

  function resetVideo(at) {
    pendingStart = at;
    lastPlace = null;
    dropAim();
    wantPlaying = true;
    hasPlayed = false;
    playedS = 0;
    savedAs = null;
    sent = {};
    anew = null;
    lastTime = null;
    override = null;
    good = choice();
    streamChoice = null;
    playing = null;
    streamPlayed = false;
    originalPlayed = false;
    swapNotice = null;
    leftSaid = false;
    stopRolling();
    autoTop = null;
    stalls = 0;
    stalledAt = -Infinity;
    steppedAt = 0;
    steppedUpAt = -Infinity;
    upAfter = UP_AFTER_S;
    takePreviews(null);
    dropFrames();
    markers = [];
    chapters = [];
    buildChapters();
    offerSkip(null);
    creditsOffered = false;
    creditsRun = { s: 0, due: false };
    question = { asking: null, held: null, put: false, tried: false, creditsS: 0, due: false, answered: false, over: false, aloneS: 0 };
    troubleAtPlayed = 0;
    clearTrouble();
    clearTimeout(seekSaveTimer);
    hideUpnext();
  }

  /* Every way of getting over a failing stream may be tried again. */
  function clearTrouble() {
    mediaRecoverUsed = false;
    fatalRestartUsed = false;
    goneRestarts = 0;
    reverts = 0;
  }

  resetVideo(startS);

  function duration() {
    /* Plex's length can differ from the file's; at the end the file's own is what the clock reaches. */
    if (video.ended && isFinite(video.duration) && video.duration > 0) return video.duration;
    if (item.duration_s > 0) return item.duration_s;
    return isFinite(video.duration) ? video.duration : 0;
  }

  /* Where the video last stood with something loaded. Safari puts it back at 0 with no seek
     when an AirPlay TV fails or lets go of it: that is not a place. */
  var lastPlace = null;
  local.addEventListener('seeking', function () {
    if (local.readyState >= 1) lastPlace = local.currentTime;
  });
  local.addEventListener('timeupdate', function () {
    if (local.readyState < 1 || local.seeking || backAtZero()) return;
    lastPlace = local.currentTime;
  });

  function backAtZero() { return local.currentTime < 1 && lastPlace >= 1; }

  function position() {
    if (aimS !== null) return aimS;
    if (pendingStart !== null) return pendingStart;
    if (video === local && lastPlace !== null && (video.readyState === 0 || backAtZero())) return lastPlace;
    return video.currentTime;
  }

  /* An icon control's name, and the same with its key as a tooltip. */
  function setName(el, label, key) {
    el.setAttribute('aria-label', label);
    el.setAttribute('title', key ? label + ' (' + key + ')' : label);
  }

  /* ---- saved settings ------------------------------------------------- */

  function readSetting(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; /* storage blocked */ }
  }

  function saveSetting(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* storage blocked */ }
  }

  function readVolume() {
    var saved = parseFloat(readSetting(VOLUME_KEY));
    if (saved >= 0 && saved <= 1) video.volume = saved;
    video.muted = readSetting(MUTED_KEY) === 'true';
  }

  /* ---- quality -------------------------------------------------------- */

  /* What a choice of quality comes to: the person's, and what stands in for it. */
  function choice() { return { quality: quality, override: override }; }
  function asked() { return override || wants(); }
  /* The choice as it plays: an Original the title is not offered in plays as Automatic. */
  function wants() { return quality === 'original' && offered === false ? 'auto' : quality; }
  /* Whether this play adapts to the connection as Automatic does: the choice is Automatic, or an
     Original that was refused or left for this play, which is not the choice stored. */
  function adapts() {
    return wants() === 'auto' || quality === 'original' && playing !== 'original' && !!(override || originalWhy);
  }
  function isNew() { return good.quality !== quality || good.override !== override; }
  function mayRevert() { return isNew() && reverts < MAX_REVERTS; }

  function convertRows() {
    return rows.filter(function (r) { return r.kind === 'convert'; });
  }

  function findRow(id) {
    return rows.filter(function (r) { return r.id === id; })[0];
  }

  /* The row of a quality, or the nearest lower one, the way the server picks
     it. Undefined only while there are no rows. */
  function rowFor(id) {
    var exact = findRow(id);
    if (exact && exact.kind !== 'auto') return exact;
    var converts = convertRows();
    if (id === 'original') return converts[0];
    var parts = /^(\d+)p-(\d+)$/.exec(BASIC_IDS[id] || id) || [0, AUTO_HEIGHT, AUTO_KBPS];
    return converts.filter(function (r) {
      return r.height < +parts[1] || (r.height === +parts[1] && r.bitrate_kbps <= +parts[2]);
    })[0] || converts[converts.length - 1];
  }

  /* A row in one line: "1080p · 8 Mbps". */
  function rowText(row) { return row.label + (row.detail ? ' · ' + row.detail : ''); }

  /* Its name in the menu: where conversions share a height, which of them it is, best first. */
  var STEP_NAMES = { 2: ['High', 'Low'], 3: ['High', 'Medium', 'Low'], 4: ['Best', 'High', 'Medium', 'Low'] };
  function rowName(row) {
    if (row.kind !== 'convert') return row.label;
    var same = rows.filter(function (r) { return r.kind === 'convert' && r.label === row.label; });
    var names = STEP_NAMES[same.length];
    return names ? row.label + ' ' + names[same.indexOf(row)] : row.label;
  }

  /* Whether the Original listed is what plays as it is: nothing says it is converted or failed here. */
  function playsAsStored() {
    return !cannotWhy && !originalWhy && !leftSaid && offered !== false && rows.some(function (r) { return r.kind === 'original'; });
  }

  function buildQualityMenu() {
    var hadFocus = els.qualityMenu.contains(document.activeElement);
    els.qualityMenu.textContent = '';
    addTitle(els.qualityMenu, 'Quality');
    var list = addList(els.qualityMenu);
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', 'Quality');
    rows.forEach(function (row) {
      var why = row.kind === 'original' && ROW_WHY[cannotWhy ? CANNOT_ROW[cannotWhy] : originalWhy];
      // Nothing can play it, so no choice here could: only the Original row stays, for why.
      if (cannotWhy && !why) return;
      var btn = menuRow(rowName(row), row.detail);
      if (cannotWhy) btn.setAttribute('aria-disabled', 'true');
      else btn.setAttribute('data-quality', row.id);
      var direct = row.kind === 'original' && playsAsStored() && row.height;
      if (why || direct) {
        btn.classList.add('player-menu-item--two');
        addSpan(btn.querySelector('.player-menu-main'), why ? 'player-menu-why' : 'player-menu-sub',
          why || (levelled() ? 'Direct Stream · ' : 'Direct Play · ') +
            (row.height >= 2160 ? '4K' : row.height >= 720 ? row.height + 'p' : 'SD') +
            (row.picture ? ' ' + row.picture : '') + (levelled() ? ' · sound levelled' : ''));
      }
      list.appendChild(btn);
    });
    if (cannotWhy) addNote(els.qualityMenu, NOTES_CANNOT[cannotWhy] || NOTES_CANNOT.unplayable);
    else if (away) addNote(els.qualityMenu, NOTE_QUALITY);
    else if (rows.length && !rows.some(function (r) { return r.kind === 'original'; })) addNote(els.qualityMenu, NOTES_WHY[originalWhy] || NOTE_NO_ORIGINAL);
    else if (forcedBurned()) addNote(els.qualityMenu, 'Original turns off the ' + subtitleName(forcedBurned()) + ' subtitles.');
    else if (KEPT_WHY[originalWhy] && NOTES_WHY[originalWhy] && !ROW_WHY[originalWhy]) addNote(els.qualityMenu, NOTES_WHY[originalWhy]);
    else if (forcedLeft() && convertRows().length) {
      addNote(els.qualityMenu, subtitleName(forcedLeft()) + ' subtitles are off with Original; turn them on for ' + convertRows()[0].label + '.');
    } else if (playsAsStored()) addNote(els.qualityMenu, levelled() ? NOTE_STORED_LEVELLED : NOTE_STORED);
    if (showHref) addAutoplayRow();
    showQuality();
    MM.tracks.fadeEnds(list);
    if (hadFocus) focusMenu(els.qualityMenu);
  }

  function subtitleTrack(id) {
    return tracks && tracks.subtitle_tracks.filter(function (t) { return t.id === id; })[0] || null;
  }

  /* What the chooser calls a subtitle. */
  function subtitleName(t) { return MM.tracks.describe({ subtitle: t.id, subtitle_tracks: [t] }).subtitle.short; }

  /* Signs and songs burned into the picture, which alone keep the original from playing: picking
     Original turns them off. */
  function forcedBurned() {
    var t = !away && originalWhy === 'image_subtitles' && tracks && subtitleTrack(tracks.subtitle);
    return t && t.forced ? t : null;
  }

  /* The signs and songs of the language heard, off while the original plays: burned into the
     picture, they would keep it from playing. */
  function forcedLeft() {
    if (away || playing !== 'original' || !tracks || tracks.subtitle) return null;
    var heard = (tracks.audio_tracks.filter(function (t) { return t.id === tracks.audio; })[0] || {}).language;
    return tracks.subtitle_tracks.filter(function (t) {
      return t.forced && heard && t.language === heard && (tracks.text_subtitles || []).indexOf(t.id) < 0;
    })[0] || null;
  }

  /* The part of a menu that scrolls. */
  function addList(menu) {
    var list = document.createElement('div');
    list.className = 'player-menu-list';
    list.addEventListener('scroll', function () { MM.tracks.fadeEnds(list); });
    menu.appendChild(list);
    return list;
  }

  function addAutoplayRow() {
    var rule = document.createElement('div');
    rule.className = 'player-menu-rule';
    rule.setAttribute('role', 'separator');
    els.qualityMenu.appendChild(rule);
    var btn = menuRow('Autoplay next episode', '');
    btn.setAttribute('role', 'menuitemcheckbox');
    btn.setAttribute('data-autoplay', '');
    btn.setAttribute('aria-checked', String(autoplay));
    els.qualityMenu.appendChild(btn);
  }

  function addTitle(menu, text) {
    var title = document.createElement('p');
    title.className = 'player-menu-title';
    title.setAttribute('aria-hidden', 'true');
    title.textContent = text;
    menu.appendChild(title);
  }

  function addNote(menu, text) {
    var p = document.createElement('p');
    p.className = 'player-menu-note';
    p.textContent = text;
    menu.appendChild(p);
  }

  /* A choice of a menu: what it is, the detail of it, and its tick. */
  function menuRow(main, side) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'player-menu-item player-menu-item--split';
    btn.setAttribute('role', 'menuitemradio');
    addSpan(btn, 'player-menu-main', main);
    addSpan(btn, 'player-menu-side', side);
    btn.appendChild(MM.dom.icon('i-check', 'player-menu-tick'));
    return btn;
  }

  function addSpan(parent, className, text) {
    var span = document.createElement('span');
    span.className = className;
    span.textContent = text;
    parent.appendChild(span);
    /* Keeps the texts of one control apart in its spoken name. */
    parent.appendChild(document.createTextNode(' '));
  }

  /* Tick the choice, or what stands in for it, and say on the pill what plays. */
  function showQuality() {
    var now = rowFor(playing || asked());
    var auto = wants() === 'auto' && findRow('auto');
    var ticked = auto || now;
    els.qualityMenu.querySelectorAll('[data-quality]').forEach(function (btn) {
      var id = btn.getAttribute('data-quality');
      btn.setAttribute('aria-checked', ticked && ticked.id === id ? 'true' : 'false');
      if (id === 'auto') btn.querySelector('.player-menu-side').textContent = auto && now ? rowText(now) : AUTO_SIDE;
    });
    var res = now ? (now.height ? now.height + 'p' : now.label) : 'Automatic';
    var before = '';
    var after = '';
    // A narrow pill shows the middle alone: the original is named there, its height after.
    if (now && now.kind === 'original') {
      res = 'Original';
      if (now.height) after = ' · ' + now.height + 'p';
    } else if (auto && now) before = 'Automatic · ';
    else if (now && now.label !== res) before = now.label + ' · ';
    // Where heights share a size, the menu's row says which: so does the pill.
    else if (now && rowName(now) !== now.label) res = rowName(now);
    else if (now) after = ' · ' + now.detail;
    // Nothing plays, so the pill names no quality.
    if (cannotWhy) { before = after = ''; res = 'Quality'; }
    els.qualityBtn.querySelector('[data-quality-before]').textContent = before;
    els.qualityBtn.querySelector('[data-quality-res]').textContent = res;
    els.qualityBtn.querySelector('[data-quality-after]').textContent = after;
    els.qualityBtn.setAttribute('aria-label', cannotWhy ? 'Quality' : 'Quality: ' + before + res + after);
  }

  function setQuality(value) {
    quality = value;
    /* What a TV is given is no choice for this device. */
    if (!away) saveSetting(QUALITY_KEY, value);
  }

  function chooseQuality(value) {
    /* Picked, an original kept as one that did not play here is tried again. */
    var again = value === 'original' && originalFailed;
    if (again) {
      keepFailure(originalFailed, false);
      originalFailed = offered = null;
    }
    var signsOff = value === 'original' && !!forcedBurned();
    if (signsOff) signsOffFor = item.rating_key;
    else if (value !== 'original') signsOffFor = null;
    var same = !again && !signsOff && value === quality && !override;
    pressedPlay();
    /* Even the same one: a saved choice the server does not know may stand in its place. */
    setQuality(value);
    var stopped = shown(els.message) && tryAgain;
    if (same) {
      if (stopped === retry || stopped === startAgain || stopped === tryLost || stopped === playHere) tryAgain();
      return;
    }
    reverts = 0;
    swapNotice = null;
    leftSaid = false;
    override = null;
    stalls = 0;
    stopWatching();
    if (holding) {
      good = choice();
      showQuality();
      return;
    }
    if (value === playing && streamId) {
      /* It already plays, as what Automatic picked. */
      streamChoice = choice();
      if (streamPlayed) good = streamChoice;
      showQuality();
      return;
    }
    if (stopped === playHere || hereGeneration === generation) playHere();
    else restartStream(true);
  }

  /* A new quality cannot play: go back to the one that did. */
  function revertQuality() {
    reverts++;
    noteTrouble();
    if (quality !== good.quality) {
      var stays = good.quality === 'original' && good.override || good.quality;
      var row = findRow(stays) || rowFor(good.override || good.quality);
      swapNotice = "Couldn’t change the quality." + (row ? ' Staying on ' + rowText(row) + '.' : '');
      swapInfo = false;
      setQuality(good.quality);
    } else {
      /* A step of Automatic's own that failed is not tried again soon. */
      upAfter = Math.min(upAfter * 2, UP_AFTER_MAX_S);
    }
    override = good.override;
  }

  /* What Automatic would start on: its own first pick, or lower where the connection measured slower. */
  function fallbackRow() {
    var converts = convertRows();
    var top = rowFor('auto');
    // Before a segment loads hls.js only reports its starting guess.
    var kbps = (hls && measured && hls.bandwidthEstimate || 0) / 1000;
    if (!top || !kbps) return top;
    var fits = converts.filter(function (r) { return r.bitrate_kbps <= kbps * 0.8; })[0] || converts[converts.length - 1];
    return converts.indexOf(fits) > converts.indexOf(top) ? fits : top;
  }

  /* The original did not play here: say so once the converted stream plays. Only for this play. */
  function saySwapped(label) {
    leftSaid = true;
    swapNotice = 'Original didn’t play on this browser. Playing ' + label;
    swapInfo = true;
    // Its row no longer says it plays as stored.
    buildQualityMenu();
  }

  /* This browser cannot play the source as it is: what Automatic would choose can. */
  function leaveOriginal() {
    var row = fallbackRow();
    if (!row) { fail(); return; }
    override = row.id;
    autoTop = row.id;
    if (good.quality === 'original' && !good.override) good = choice();
    saySwapped(row.label);
    // The converted stream gets a restart of its own before another copy is offered.
    fatalRestartUsed = false;
    restartStream(true);
  }

  /* The server answered a start of the original with a converted stream. */
  function keepServerFallback(data) {
    var row = (data.qualities || []).filter(function (r) { return r.id === playing; })[0];
    // Plex converting the file is no failure of this browser's: the menu says why.
    if (data.original_why !== 'plex_converts') saySwapped(row ? row.label : playing);
    // Listed, the original is asked for again at each restart: this play stays on what plays.
    if ((data.qualities || []).some(function (r) { return r.kind === 'original'; })) {
      override = playing;
      autoTop = playing;
      if (good.quality === 'original' && !good.override) good = choice();
      streamChoice = choice();
    }
  }

  /* What the server's answer to a start says about the qualities. */
  function takeQualities(data) {
    playing = data.quality || asked();
    var why = originalWhy;
    var cannot = cannotWhy;
    cannotWhy = null;
    if (!away) {
      copiedKind = data.copied || null;
      originalFailed = data.original_failed || null;
      // Offered after it failed here, it plays only once picked.
      offered = !originalFailed && (data.qualities || []).some(function (r) { return r.kind === 'original'; });
      originalWhy = data.original_why || null;
      if (quality === 'original' && !override && playing !== 'original' && originalWhy && !KEPT_WHY[originalWhy] && !leftSaid) {
        keepServerFallback(data);
      }
    }
    if (!override && adapts()) autoTop = playing;
    var changed = data.qualities && data.qualities.length &&
      (JSON.stringify(data.qualities) !== JSON.stringify(rows) || why !== originalWhy);
    if (changed) rows = data.qualities;
    if (changed || cannot) {
      buildQualityMenu();
    } else {
      showQuality();
    }
  }

  /* ---- automatic quality ---------------------------------------------- */

  var waitTimer = null;

  function stopWatching() {
    clearTimeout(waitTimer);
    waitTimer = null;
  }

  function stopRolling() {
    rolling = false;
    stopWatching();
    stalled = false;
  }

  /* The buffer ran dry while the video was playing on its own: a seek or a
     start that has to wait says nothing about the quality. */
  function noteStall() {
    if (swapping || airplayed()) return;
    if (!rolling) {
      if (waitTimer === null) watchWait();
      return;
    }
    stopRolling();
    /* What was loaded before is all played. */
    if (lost) countLost();
    if (noneSince !== null) noneSince = Date.now();
    stalled = true;
    if (lost || noneSince !== null) return;
    if (!stepsDown() || !countSlow()) watchWait();
  }

  /* While the picture waits it is looked at every so often: a connection may be slow, or drop
     and say nothing. */
  function watchWait() {
    stopWatching();
    if (lost || noneSince !== null) return;
    waitTimer = setTimeout(lookAtWait, STALL_MS);
  }

  function lookAtWait() {
    var h = hls;
    var since = waitingSince;
    var waits = function () { return h && h === hls && since !== null && since === waitingSince && !swapping && !airplayed(); };
    waitTimer = null;
    if (!waits()) return;
    ifReached(function () {
      if (waits() && !(stalled && stepDown())) watchWait();
    }, function () {
      if (waits()) loseLoads(h, 'segment');
    });
  }

  /* Whether a slow connection moves what plays: Automatic's own step, or an original, which a conversion replaces. */
  function stepsDown() { return adapts() || playing === 'original'; }

  /* Whether this sign of a slow connection, with the last, made for a step down. */
  function countSlow() {
    stalls = playedS - stalledAt <= STALL_WINDOW_S ? stalls + 1 : 1;
    stalledAt = playedS;
    return stalls > 1 && stepDown();
  }

  function stepTo(row) {
    stalls = 0;
    steppedAt = playedS;
    override = row.id;
    restartStream(true);
  }

  /* What is left below what plays. */
  function lowerRows() {
    var converts = convertRows();
    return converts.slice(converts.indexOf(rowFor(playing)) + 1);
  }

  /* One step, or further where the connection measured slower than that. One
     that has played nothing has measured nothing: half of what is left. */
  function stepDown() {
    if (away || !stepsDown() || starting || !streamId || airplayed()) return false;
    // An original that cannot keep up is left for what Automatic would choose.
    if (playing === 'original') {
      if (!convertRows().length) return false;
      leaveOriginal();
      return true;
    }
    var lower = lowerRows();
    if (!lower.length) return false;
    if (playedS - steppedUpAt <= UP_TRIAL_S) upAfter = Math.min(upAfter * 2, UP_AFTER_MAX_S);
    var last = lower[lower.length - 1];
    var kbps = (hls && hls.bandwidthEstimate || 0) / 1000;
    if (!streamPlayed) stepTo(lower[Math.floor((lower.length - 1) / 2)]);
    else if (!kbps) stepTo(lower[0]);
    else stepTo(lower.filter(function (r) { return r.bitrate_kbps <= kbps * 0.8; })[0] || last);
    return true;
  }

  function maybeStepUp() {
    if (away || !adapts() || !autoTop || starting || swapping || menuOpen() || airplayed()) return;
    if (playedS - Math.max(steppedAt, stalledAt) < upAfter) return;
    if (duration() - video.currentTime < UP_LEFT_S) return;
    var converts = convertRows();
    var at = converts.indexOf(rowFor(playing));
    if (at <= converts.indexOf(rowFor(autoTop))) return;
    var kbps = (hls && hls.bandwidthEstimate || 0) / 1000;
    if (kbps && kbps < converts[at - 1].bitrate_kbps * 1.5) return;
    steppedUpAt = playedS;
    stepTo(converts[at - 1]);
  }

  /* ---- messages and loading ------------------------------------------- */

  function setLoading(on) {
    root.classList.toggle('is-loading', on);
    if (!on) trackHold = false;
    if (!on) waitingSince = null;
    else if (waitingSince === null) waitingSince = Date.now();
    showIntro();
    showNotice();
    showPlayState();
  }

  /* While a title starts here, its name stands in for the spinner; what plays elsewhere keeps its own. */
  var introTimer = null;
  function introDue() {
    return root.classList.contains('is-loading') && (!hasPlayed || switching) && (wantPlaying || starting) && !away && !attempt && !holding;
  }

  function showIntro() {
    var due = introDue();
    root.classList.toggle('is-starting', due);
    if (!due) {
      clearTimeout(introTimer);
      introTimer = null;
      if (root.classList.contains('is-intro')) {
        /* The name hides a held frame: over a picture that plays now, it is not to show again. */
        if (video.readyState >= 3) releaseFrame();
        root.classList.add('is-intro-out');
        root.classList.remove('is-intro');
      }
    } else if (introTimer === null && !root.classList.contains('is-intro')) {
      introTimer = setTimeout(function () {
        introTimer = null;
        if (!introDue()) {
          showIntro();
          return;
        }
        root.classList.remove('is-intro-out');
        /* The drawing kept its end; a reflow with neither class drops it, so it starts over. */
        void root.offsetWidth;
        root.classList.add('is-intro');
      }, INTRO_AFTER_MS);
    }
  }

  var heldForSeek = false;
  var heldFor = 0;           // bumps as a frame is held or let go; what waits for an older one is dropped

  /* Draw the frame on screen over the video, so tearing the stream down
     does not leave the picture black. It dims where another video follows. */
  function holdFrame(another) {
    heldFor++;
    heldForSeek = false;
    root.classList.toggle('is-switching', !!another);
    if (!shown(hold) && video.readyState >= 2 && video.videoWidth) {
      hold.width = video.videoWidth;
      hold.height = video.videoHeight;
      try { hold.getContext('2d').drawImage(video, 0, 0); } catch (e) { return; }
    } else if (hold.hidden) {
      return;
    }
    show(hold);
    root.classList.add('is-held');
  }

  function releaseFrame() {
    heldFor++;
    heldForSeek = false;
    leave(hold);
    root.classList.remove('is-held');
  }

  /* The browser says it plays before it shows any of it, and before it has come to its place:
     once a frame from there is on screen the held one fades. */
  function releaseOnceSeen() {
    var mine = ++heldFor;
    var seen = function () { if (mine === heldFor) releaseFrame(); };
    var there = function () {
      video.removeEventListener('seeked', there);
      if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(seen);
      else requestAnimationFrame(function () { requestAnimationFrame(seen); });
    };
    setTimeout(seen, SEEN_WAIT_MS);
    if (video.seeking) video.addEventListener('seeked', there);
    else there();
  }

  /* `again` is what Try again does; without it there is no such button. The last
     frame stays under a message that the video can go on from. */
  var tryAgain = null;
  function showMessage(text, again, card) {
    closeCopy();
    tryAgain = again;
    swapping = false;
    if (again !== tryLost && again !== playHere) releaseFrame();
    if (shown(els.rate)) dropRating();
    /* A message is no hand-over: the name goes at once, not by a fade over the text. */
    root.classList.remove('is-intro', 'is-intro-out');
    setLoading(false);
    hideWait();
    els.messageText.textContent = text;
    // The card of another copy has its own words.
    els.messageText.hidden = !!(card && card.copy);
    els.retry.hidden = !again || !!card;
    els.messageLine.hidden = !card || !!card.copy;
    els.messageLine.textContent = card ? card.line : '';
    /* A card that asks something is read to its end. */
    els.messageLine.classList.toggle('player-card-line--full', !!card);
    if (card && card.note) {
      var note = document.createElement('span');
      note.className = 'player-card-note';
      note.textContent = card.note;
      els.messageLine.appendChild(note);
    }
    els.messageBack.hidden = els.retry.parentNode.hidden = !!card;
    els.messageActs.hidden = !card || !!card.copy;
    els.messageActs.textContent = '';
    if (card) card.acts.forEach(addAct);
    els.retry.textContent = again === playHere || again === playAnyway ? 'Play here' : 'Try again';
    els.play.disabled = !again;
    show(els.message);
    showPlayState();
    showSkip();
    swapNotice = null;
    showControls();
    /* No button of a card that came by itself: a press meant for the picture is not for it. */
    (card ? els.message : again ? els.retry : els.messageBack).focus();
  }

  /* A file that cannot play here: the card of another copy, which offers it, or shows the steps of
     the swap and what it came to, and asks the server as it goes. *again* starts the title
     again, where the new copy is in. */
  var copyCard = null;
  function closeCopy() {
    if (copyCard) copyCard.close();
    copyCard = null;
  }
  function showCopy(reason, again) {
    // The message is the card's frame, so that it is a message to every part of the player.
    showMessage('', null, { copy: true, line: '', acts: [] });
    copyCard = MM.anotherCopy.open(els.message, {
      key: item.rating_key,
      reason: reason,
      bare: true,
      failed: true,
      onBack: goBack,
      onPlay: function () { copyCard = null; again(); },
    });
  }

  /* A choice of a message's, as [what it says, what it does]; the first stands out. */
  function addAct(act, n) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'player-pill' + (n ? '' : ' player-pill--primary');
    btn.textContent = act[0];
    btn.addEventListener('click', act[1]);
    els.messageActs.appendChild(btn);
  }

  /* The first of the controls that are there. */
  function focusControls() {
    paintAway();
    (!isAway() || swapping ? els.play : onTv() && !els.openRemote.hidden ? els.openRemote : video.ended ? els.bring : els.play).focus();
  }

  function hideMessage() {
    els.play.disabled = false;
    closeCopy();
    if (!shown(els.message)) return;
    if (els.message.contains(document.activeElement)) focusControls();
    leave(els.message);
    showPlayState();
    showWait();
  }

  /* ---- a lost connection ----------------------------------------------- */

  /* While the video does not come: since when (`at`), what asks `again`, what
     tidies up once it `gaveUp`, the next `wait`, whether the message is up
     (`over`), and when mediaman, silent till then, answered again (`backAt`).
     What asks again drops a try still under way; one that is better left under
     way has a `look` instead, which the timer makes. */
  var lost = null;
  var backRounds = 0;        // times it was tried again under the message with nothing played since

  function waitOut(again, gaveUp, look) {
    if (!lost) {
      lost = { at: Date.now(), gaveUp: gaveUp, wait: LOST_FIRST_MS, over: false, tryTimer: null };
      countLost();
      showNotice();
    }
    stopWatching();
    if (lost.over) return;
    lost.again = again;
    clearTimeout(lost.tryTimer);
    lost.tryTimer = setTimeout(function () {
      lost.tryTimer = null;
      if (look && !lostLong()) look();
      else tryUnattended();
    }, lost.wait);
    lost.wait = Math.min(lost.wait * 2, LOST_MAX_MS);
  }

  function askAgain() {
    clearTimeout(lost.tryTimer);
    lost.tryTimer = null;
    lost.again();
  }

  /* Whether nobody may be there any more: timers stand still while a computer sleeps. */
  function lostLong() { return Date.now() - lost.at >= ASK_AFTER_MS; }

  function tryUnattended() {
    if (lostLong()) giveUp();
    else askAgain();
  }

  /* The person moved, in a drop. */
  function tryAtOnce() {
    if (!lost || lost.over) return;
    lost.at = Date.now();
    lost.wait = LOST_FIRST_MS;
    askAgain();
  }

  /* Something went unanswered: a server that answers a light request is only slow. Neither
     is called where a drop was found meanwhile and is being tried again. */
  function ifReached(yes, no) {
    var askedAt = Date.now();
    MM.reach.ask(function () {
      if (lost && (lost.over || lost.tryTimer !== null)) return;
      if (MM.reach.gap() && bytesAt < askedAt) { no(); return; }
      reached();
      yes();
    }, true);
  }

  /* While `open` says so nothing has come: the server may be slow, or the connection lost. */
  function watchSlow(open, unreached) {
    setTimeout(function () {
      if (!open()) return;
      ifReached(function () { watchSlow(open, unreached); }, function () { if (open()) unreached(); });
    }, SLOW_NOTICE_MS);
  }

  /* What was loaded before may still play for long, and a silence of mediaman's is core/reach.js's
     to tell the end of. */
  function countLost() {
    clearTimeout(lost.endTimer);
    lost.endTimer = setTimeout(function () {
      if (waitingSince === null && !lost.stuck || MM.reach.gap()) countLost();
      else giveUp();
    }, LOST_FOR_MS);
  }

  MM.reach.watch(function () {
    if (MM.reach.lost() && lost && !lost.over && waitingSince !== null) giveUp();
  });

  /* As mediaman answers again. A load that failed while it answered all along keeps to its waits. */
  function heardAgain() {
    MM.reach.when(heardAgain, true, true);
    if (!lost) return;
    if (!lost.over) {
      if (Date.now() - MM.reach.began() < LOST_FIRST_MS) return;
      lost.backAt = Date.now();
      countLost();
      lost.wait = LOST_FIRST_MS;
      // A try under way may be answered yet.
      if (lost.tryTimer === null) return;
    }
    cameBack();
  }
  MM.reach.when(heardAgain, true, true);

  function giveUp() {
    clearTimeout(lost.tryTimer);
    clearTimeout(lost.endTimer);
    noneSince = null;
    lost.over = true;
    if (lost.gaveUp) lost.gaveUp();
    leaveNative();
    // Already up, it is not said again, nor does it take the focus.
    if (!(lost.stuck && shown(els.message) && tryAgain === tryLost)) {
      var words = MM.reach.words();
      showMessage(MM.reach.lost() && !lost.stuck ? words.title + '. ' + words.line : MSG_STOPPED, tryLost);
    }
    if (backRounds < BACK_ROUNDS) watchBack();
  }

  function watchBack() {
    clearTimeout(lost.backTimer);
    lost.backTimer = setTimeout(function () {
      if (lostLong()) return;
      if (MM.reach.gap() || document.visibilityState === 'hidden') { watchBack(); return; }
      backRounds++;
      cameBack();
    }, BACK_EVERY_MS);
  }

  /* `quietly`: by itself, the card that the video stopped loading stays up until a load comes or
     the person acts, as the server answering says nothing of the loads. */
  function goOnTrying(quietly) {
    clearTimeout(lost.backTimer);
    lost.over = false;
    lost.wait = LOST_FIRST_MS;
    countLost();
    if (quietly && lost.stuck) {
      askAgain();
      return;
    }
    if (lost.stuck) {
      lost.stuck = false;
      watchStuck();
    }
    hideMessage();
    setLoading(video.ended || video.readyState < 3);
    askAgain();
  }

  /* Try again. */
  function tryLost() {
    pressedPlay();
    backRounds = 0;
    lost.at = Date.now();
    wantPlaying = true;
    if (streamId && video.paused && !video.ended) play();
    goOnTrying();
  }

  function endLost() {
    if (!lost) return;
    clearTimeout(lost.tryTimer);
    clearTimeout(lost.endTimer);
    clearTimeout(lost.backTimer);
    clearTimeout(lost.stuckTimer);
    lost = null;
    showNotice();
  }

  function reached() {
    MM.reach.answered();
    if (!lost) return;
    if (lost.over || lost.stuck) hideMessage();
    if (lostLong()) {
      wantPlaying = false;
      video.pause();
    }
    endLost();
    watchWait();
  }

  /* What the picture has waited for long enough to be told; asks again when it will have. */
  var noticeTimer = null;
  function noticeDue() {
    var text = null;
    var since;
    var after = SLOW_NOTICE_MS;
    if (waitingSince === null) {
      return null;
    } else if (lost) {
      if (!lost.over && !lost.stuck) text = NOTICE_LOST;
      since = waitingSince;
      after = LOST_NOTICE_MS;
    } else if (noneSince !== null) {
      text = NOTICE_BUSY;
      since = noneSince;
    } else if (startedAt !== null) {
      text = NOTICE_STARTING;
      since = startedAt;
    }
    if (!text) return null;
    var left = Math.max(since, waitingSince) + after - Date.now();
    if (left <= 0) return text;
    noticeTimer = setTimeout(showNotice, left);
    return null;
  }

  function showNotice() {
    clearTimeout(noticeTimer);
    var text = noticeDue();
    if (!text) {
      leave(els.lost);
      return;
    }
    if (shown(els.lost) && els.lost.textContent === text) return;
    els.lost.textContent = text;
    show(els.lost);
  }

  /* The start goes on under the words, and what it brings takes them away; a drop or a busy
     server says so itself first. */
  var slowTimer = null;
  function watchStart() {
    var gen = generation;
    var from = Date.now();
    clearTimeout(slowTimer);
    slowTimer = setTimeout(function check() {
      if (gen !== generation || away || startedAt === null || bytesAt >= from || shown(els.message)) return;
      if (lost || noneSince !== null) { slowTimer = setTimeout(check, SLOW_NOTICE_MS); return; }
      showMessage(MSG_START_SLOW, startAgain);
    }, START_SLOW_MS);
  }

  function startAgain() { retry(); }

  function startCame() {
    if (!shown(els.message) || tryAgain !== startAgain) return;
    hideMessage();
    setLoading(video.readyState < 3);
  }

  function cameBack() {
    if (!lost) return;
    if (lost.over && lostLong()) {
      // It is reached, and waits for a press.
      els.messageText.textContent = MSG_STOPPED;
      return;
    }
    if (lost.over) goOnTrying(true);
    else tryUnattended();
  }

  window.addEventListener('online', cameBack);

  /* A request was taken; from now on a wait is the connection's. */
  function taken() {
    var refused = noneSince !== null;
    noneSince = null;
    if (refused) watchWait();
    showNotice();
  }

  function noneTooLong() {
    var b = video.buffered;
    for (var i = 0; i < b.length; i++) {
      /* Less is a stall too. */
      if (b.start(i) <= video.currentTime && b.end(i) - video.currentTime > 1) noneSince = null;
    }
    if (noneSince === null) noneSince = Date.now();
    showNotice();
    return Date.now() - noneSince >= NONE_FOR_MS;
  }

  /* Whether a proxy, not mediaman, answered: one in front of it says so with these. */
  function fromProxy(status) {
    return (status >= 502 && status <= 504) || status >= 520;
  }

  /* ---- streams -------------------------------------------------------- */

  function stopUrl(id) { return '/api/watch/stream/' + encodeURIComponent(id) + '/stop'; }

  function stopOnServer(id) {
    MM.api.post(stopUrl(id)).catch(function () { /* the server drops it when nothing asks for it */ });
  }

  function destroyHls() {
    if (hls) {
      var old = hls;
      hls = null;
      old.destroy();
    }
  }

  /* A start that hangs in a drop holds a connection, and presses could pile them up. */
  var lastStart = null;
  function endHungStart() {
    if (lastStart) lastStart.abort();
  }

  /* The start asked for: for this video, or for a TV of the browser's own, by *toWay*, which takes
     nothing said of what this browser plays or draws. */
  function startBody(toWay) {
    var here = !away && !toWay;
    var way = away ? away.way : toWay;
    var body = {
      rating_key: item.rating_key,
      quality: asked(),
      page: pageId,
      asked_s: Math.max(0, Date.now() - pressedAt) / 1000,
    };
    if (away && subtitle !== null) body.subtitle = subtitle;
    if (away && audio !== null) body.audio = audio;
    /* A Chromecast shows a text subtitle as a track of its own. */
    if (way && way.id === 'cast') body.text_tracks = true;
    if (here) body.decodes = decodes();
    if (here && signsOffFor === item.rating_key && asked() === 'original') body.subtitle = 'off';
    /* An AirPlay TV is given the address alone, and shows nothing drawn here: it is burned in. */
    if (here && DRAWS_TEXT && !local.webkitCurrentPlaybackTargetIsWireless) body.text_subtitles = true;
    return body;
  }

  /* Whether a text subtitle can be drawn here over the picture, which leaves it as it is. */
  var DRAWS_TEXT = typeof local.addTextTrack === 'function' && typeof window.VTTCue === 'function';

  /* What this browser says it decodes of the video Plex can send as it is, less the sorts that
     did not play here. hls.js makes MP4 of HEVC in MPEG-TS, so either plays where MP4 does; but
     an Apple TV, given the stream itself over AirPlay, plays HEVC in MP4 alone. */
  var decodable = null;
  function decodes() {
    if (!decodable) {
      var M = window.ManagedMediaSource || window.MediaSource || window.WebKitMediaSource;
      var can = function (codecs) {
        return codecs.some(function (codec) {
          try { return Boolean(M && M.isTypeSupported && M.isTypeSupported('video/mp4; codecs="' + codec + '"')); } catch (e) { return false; }
        });
      };
      var hevc = function (profile) { return ['hvc1.' + profile, 'hev1.' + profile]; };
      var high = function (query) { return Boolean(window.matchMedia && window.matchMedia(query).matches); };
      var level = 41;
      [[42, '2A'], [51, '33'], [52, '34']].some(function (step) {
        if (!can(['avc1.6400' + step[1]])) return true;
        level = step[0];
        return false;
      });
      var main = can(hevc('1.6.L120.90'));
      decodable = {
        h264_level: level,
        hevc_ts: main,
        hevc_mp4: main,
        main10: can(hevc('2.4.L120.90')),
        uhd: can(hevc('2.4.L153.90')),
        hdr: high('(dynamic-range: high)') || high('(video-dynamic-range: high)'),
        dv5: can(['dvh1.05.06', 'dvhe.05.06']),
      };
    }
    var out = { failed: keptFailures().map(function (entry) { return entry.split('@')[0]; }) };
    for (var name in decodable) out[name] = decodable[name];
    if (local.webkitCurrentPlaybackTargetIsWireless) out.hevc_ts = false;
    return out;
  }
  function keptFailures() {
    return (readSetting(FAILED_KEY) || '').split(' ').filter(function (entry) {
      var at = Number(entry.split('@')[1]);
      return entry && !isNaN(at) && Date.now() - at < FAILED_KEPT_MS;
    });
  }
  /* The sort of original that plays, or did not, kept as one that does not or forgotten. */
  function keepFailure(kind, failed) {
    if (!kind) return;
    var kept = keptFailures().filter(function (entry) { return entry.split('@')[0] !== kind; });
    if (failed) kept.push(kind + '@' + Date.now());
    saveSetting(FAILED_KEY, kept.slice(-32).join(' '));
  }

  /* Start a stream at `pos`; one retry before the error is shown. */
  function startStream(pos) {
    dropGone();
    var gen = ++generation;
    if (lost) endHungStart();
    endLost();
    noneSince = null;
    // One started again before the last played goes on under the same words.
    if (startedAt === null) startedAt = Date.now();
    watchStart();
    dropAim();
    starting = true;
    pendingStart = pos;
    lastTime = null;
    playing = null;
    streamPlayed = false;
    stopRolling();
    showQuality();
    hideMessage();
    setLoading(true);

    function gaveUp() { starting = false; }

    var attempts = 0;
    function tryStart(tries) {
      var mine = ++attempts;
      var dropped = function () { return gen !== generation || mine !== attempts; };
      var again = function () {
        starting = true;
        swapping = true;
        endHungStart();
        tryStart(tries);
      };
      /* The connection that dropped has not come back, or the server hangs. */
      var unanswered = function () {
        if (lost) waitOut(again, gaveUp);
        else fail();
      };
      var open = true;
      var waits = function () { return open && !dropped(); };
      /* It may still be answered: asked again only once the server is there. */
      var look = function () {
        if (!waits()) return;
        ifReached(function () {
          // Its own answer may be what ended the look: that is taken first.
          setTimeout(function () { if (waits()) again(); }, 0);
        }, function () { if (waits()) waitOut(again, gaveUp, look); });
      };
      watchSlow(waits, function () { waitOut(again, gaveUp, look); });
      var answered = function () {
        open = false;
        clearTimeout(limit);
      };
      var limit = setTimeout(function () {
        answered();
        if (dropped()) return;
        attempts++;
        unanswered();
      }, START_WAIT_MS);
      var abort = lastStart = new AbortController();
      var body = startBody();
      if (MAY_AIRPLAY && !away) body.airplay = true;
      var start = MM.api.post(away ? CAST_URL : '/api/watch/stream', body, { signal: abort.signal });
      start.then(answered, answered);
      return start
        .then(function (data) {
          if (dropped()) {
            if (data && data.stream_id) stopOnServer(data.stream_id);
            return;
          }
          starting = false;
          reached();
          streamId = data.stream_id;
          streamChoice = choice();
          if (body.decodes) toldTs = body.decodes.hevc_ts;
          takeQualities(data);
          takeTracks(data);
          takeDrawn(data);
          heardLoud(data.loud);
          switched(data);
          pickQueued();
          if (away) {
            if (data.markers) takeMarks(data);
            nextThumb();
            loadAway(data);
            return;
          }
          takePreviews(data.previews);
          takeMarks(data);
          nextThumb();
          if (aimS !== null) land();
          airplayUrl = data.airplay || null;
          /* An AirPlay TV chosen while it started shows nothing drawn here, nor HEVC in MPEG-TS. */
          if (((drawn && body.text_subtitles) || tvCannotPlay()) && local.webkitCurrentPlaybackTargetIsWireless) {
            restartStream(true, pendingStart);
            return;
          }
          attach(data.playlist, pendingStart);
        })
        .catch(function (err) {
          if (dropped()) return;
          var status = err && typeof err.status === 'number' ? err.status : 0;
          var code = err && err.error;
          if (code === 'network_error' || (fromProxy(status) && code === 'http_' + status)) {
            waitOut(again, gaveUp);
            return;
          }
          reached();
          /* Asked for by itself, after the person asked another page. */
          if (status === 410 && code === 'replaced') { streamReplaced(); return; }
          if (tries < 1 && RETRY_STATUS[status]) return tryStart(tries + 1);
          if (trackSwitch && trackSwitch.want && code !== 'track_unavailable') {
            /* Not for the tracks: the choice stays, for the next start, and the failure is said
               as any other. */
            dropSwitch();
          } else if (trackSwitch && trackSwitch.want) {
            /* The new tracks would not start: the old ones again, also as what is kept. */
            var failed = trackSwitch;
            trackSwitch = null;
            subtitle = subtitleGood;
            audio = audioGood;
            if (tracks) {
              tracks.audio = failed.before.audio;
              tracks.subtitle = failed.before.subtitle;
            }
            swapNotice = MM.tracks.said(failed.what, trackState(), true);
            swapInfo = false;
            chooser.changing(false);
            return putBack(failed).then(function () { if (!dropped()) return tryStart(tries); });
          }
          /* A file Plex cannot play, for whatever cause, is told from the rest. */
          var cannot = /^unplayable/.test(code || '');
          var known = err && (START_ERRORS[err.error] || (cannot && START_ERRORS.unplayable));
          if (status === 422 && !known && quality !== 'auto' && !hasPlayed) {
            /* A saved choice the server does not know. It stays saved. */
            quality = 'auto';
            good = choice();
            showQuality();
            return tryStart(tries);
          }
          if (mayRevert() && (!known || known.retry)) {
            /* The old stream is already stopped. */
            revertQuality();
            return startStream(position());
          }
          starting = false;
          queuedPick = null;
          if (cannot) {
            cannotWhy = code;
            buildQualityMenu();
            showCopy(NOTES_CANNOT[code] || NOTES_CANNOT.unplayable, retry);
          } else showMessage(known ? known.text : MSG_FAILED, known && !known.retry ? null : retry);
        });
    }
    return tryStart(0);
  }

  var playlistUrl;

  /* ---- AirPlay of this video ------------------------------------------- */

  /* What hls.js plays comes from the page's own memory, which Safari cannot hand to a TV: with
     that alone, a TV chosen for AirPlay gets the sound and the picture stays here. So in Safari
     the video also gets the same stream's address with a ticket in it, which the TV reads with
     no session, and Safari moves to it, at the same place, once a TV is chosen; however it is
     chosen, since iOS hands the TV to what plays. */
  var MAY_AIRPLAY = !!window.WebKitPlaybackTargetAvailabilityEvent;
  var airplayUrl = null;
  /* The hls.js stopped for a TV, while it is, and how long Safari is given to move to the TV's
     address: a sound-only target, such as a HomePod, or a TV lost first, leaves what hls.js feeds
     playing here, and that must go on loading. */
  var tvHeld = null;
  var tvHeldTimer = null;
  var TV_TAKES_MS = 5000;

  function offerTv(h) {
    /* hls.js plays a source of its own where Safari has ManagedMediaSource; from src, none
       other is read. */
    if (h !== hls || !airplayUrl || local.hasAttribute('src') || !local.querySelector('source')) return;
    var source = document.createElement('source');
    source.type = 'application/x-mpegURL';
    source.src = airplayUrl;
    local.appendChild(source);
    /* hls.js turns AirPlay off, as Safari needs where there is no such address. */
    local.disableRemotePlayback = false;
    if (playOn) playOn.changed();
  }

  /* Whether Safari plays the video from that address, not from what hls.js feeds. */
  function fromTicket() {
    return !!local.currentSrc && local.currentSrc.indexOf('blob:') !== 0;
  }

  /* Whether a TV plays the video: from that address, on a TV or here once it left the TV; or
     while Safari is still moving it there. */
  function airplayed() {
    if (!hls) return false;
    return fromTicket() || (tvHeld === hls && !!local.webkitCurrentPlaybackTargetIsWireless);
  }

  /* Whether what plays is an original of HEVC in MPEG-TS, which hls.js plays here and an Apple TV
     does not. */
  function tvCannotPlay() {
    return !!copiedKind && /^hevc/.test(copiedKind) && !/-mp4$/.test(copiedKind);
  }

  /* The TV reads the stream itself. */
  function holdForTv(h) {
    h.stopLoad();
    stopWatching();
    tvHeld = h;
    clearTimeout(tvHeldTimer);
    tvHeldTimer = setTimeout(function () { if (!fromTicket()) loadHere(h); }, TV_TAKES_MS);
    showControls();
  }

  /* What the last start told of HEVC in MPEG-TS, which an AirPlay TV does not play. An original
     with levelled sound goes in MPEG-TS alone, so there the Original row says what the server
     answered to that, and is asked again where AirPlay changed it. */
  var toldTs = null;
  function rowsStale() {
    return toldTs !== null && toldTs !== decodes().hevc_ts && playing !== 'original' && levelled() &&
      (!originalWhy || originalWhy === 'browser_cannot_play');
  }

  function letTvGo() {
    clearTimeout(tvHeldTimer);
    tvHeld = null;
  }

  /* hls.js goes on loading from the place, where it was stopped for a TV that never took it. */
  function loadHere(h) {
    var held = tvHeld === h && h === hls;
    letTvGo();
    if (held) h.startLoad(position());
  }

  /* Safari loads the TV's address from its start, since only hls.js knows where to begin: when
     a TV is chosen, and again for each new stream, such as one started after a long pause. So
     the video goes back to its place; and hls.js stops again for a TV that took it late. */
  local.addEventListener('loadedmetadata', function () {
    if (!hls || !fromTicket()) return;
    var at = aimS !== null || pendingStart !== null ? position() : lastPlace;
    if (at !== null && Math.abs(local.currentTime - at) > 2) local.currentTime = within(at);
    /* The TV may land a little past it, and the place is the TV's from here on. */
    pendingStart = null;
    dropAim();
    if (tvHeld !== hls && local.webkitCurrentPlaybackTargetIsWireless) holdForTv(hls);
  });

  local.addEventListener('webkitcurrentplaybacktargetiswirelesschanged', function () {
    if (!hls) return;
    if (local.webkitCurrentPlaybackTargetIsWireless) {
      holdForTv(hls);
      /* A new stream the TV plays: the subtitle drawn here burned in, and HEVC not in MPEG-TS. */
      if ((drawn || tvCannotPlay() || rowsStale()) && !away) restartStream(true);
      return;
    }
    /* Back from the TV: hls.js plays it here again, where the TV got to. Safari may still name
       the address of a stream that a new one replaced, whose hls.js already plays here. */
    if (fromTicket()) {
      letTvGo();
      if (!away && airplayUrl && local.currentSrc.slice(-airplayUrl.length) === airplayUrl) restartStream(true);
      return;
    }
    if (rowsStale() && !away) {
      letTvGo();
      restartStream(true);
      return;
    }
    loadHere(hls);
  });

  function attach(playlist, pos) {
    destroyHls();
    playlistUrl = playlist;
    measured = false;
    var h = new Hls({
      /* The page's CSP allows no blob: worker, so hls.js is given its worker as a file of ours. */
      enableWorker: !!HLS_WORKER,
      workerPath: HLS_WORKER,
      startPosition: pos,
      maxBufferLength: 30,
      /* What has played is let go of past this, not kept for the whole episode. */
      backBufferLength: BACK_BUFFER_S,
      preferManagedMediaSource: true,
      xhrSetup: function (xhr, url) {
        if (!/\/seg\//.test(url)) return;
        xhr.addEventListener('readystatechange', function () {
          if (h !== hls || xhr.status !== 200) return;
          bytesAt = Date.now();
          if (xhr.readyState === 2) taken();
        });
      },
    });
    hls = h;
    failsInRow = 0;
    nudges = 0;
    nudgedAtPlayed = playedS;
    nudged = personSeeks = false;
    var waits = true;        // for the playlist
    watchSlow(function () { return waits && h === hls; }, function () { loseLoads(h, 'manifest'); });
    h.on(Hls.Events.MEDIA_ATTACHING, function () { offerTv(h); });
    h.on(Hls.Events.ERROR, function (event, data) {
      waits = false;
      if (h === hls) onHlsError(data);
    });
    h.on(Hls.Events.MANIFEST_PARSED, function () {
      waits = false;
      if (h !== hls) return;
      reached();
      swapping = false;
      playAsWanted();
    });
    h.on(Hls.Events.FRAG_LOADED, function () {
      if (h !== hls) return;
      measured = true;
      failsInRow = 0;
      bytesAt = Date.now();
      taken();
      reached();
      startCame();
    });
    h.loadSource(playlist);
    h.attachMedia(video);
  }

  function playAsWanted() {
    if (wantPlaying) play();
    else setLoading(false);
  }

  /* hls.js has stopped at an error of this stream's that may pass: go on loading. */
  function loadAgain(h, details) {
    /* A TV that took the video meanwhile reads the stream itself: a new hls.js would also take
       the TV's address off the video, and the video off the TV. */
    if (h !== hls || airplayed()) return;
    if (/^manifest/.test(details)) attach(playlistUrl, position());
    else h.startLoad(pendingStart === null ? -1 : pendingStart);
  }

  /* Nothing is heard of what it loads: stop, and ask again later. */
  function loseLoads(h, details) {
    var id = streamId;
    h.stopLoad();
    MM.reach.failed();
    /* A try for the playlist is a new hls.js. */
    waitOut(function () { if (id === streamId) loadAgain(hls, details); });
    if (!lost.stuckTimer && !lost.over && !lost.stuck) watchStuck();
  }

  /* Once the picture has waited long enough, a server that answers while the video's loads fail
     is no lost connection: the person is offered a way out, as the loads go on being tried. */
  function watchStuck() {
    var from = waitingSince === null ? Date.now() : Math.max(waitingSince, lost.backAt || 0);
    clearTimeout(lost.stuckTimer);
    lost.stuckTimer = setTimeout(lookStuck, Math.max(LOST_FIRST_MS, from + STUCK_MS - Date.now()));
  }

  function lookStuck() {
    if (!lost || lost.over || lost.stuck) return;
    if (waitingSince === null || MM.reach.gap() || Date.now() - Math.max(waitingSince, lost.backAt || 0) < STUCK_MS) {
      watchStuck();
      return;
    }
    lost.stuck = true;
    leaveNative();
    showMessage(MSG_STOPPED, tryLost);
  }

  /* hls.js empties the video and fills it again, but says nothing of its place or of play. */
  function recoverMedia() {
    var h = hls;
    pendingStart = position();
    dropAim();
    lastTime = null;
    swapping = true;
    stopRolling();
    holdFrame();
    setLoading(true);
    video.addEventListener('loadedmetadata', function goOn() {
      video.removeEventListener('loadedmetadata', goOn);
      if (h !== hls) return;
      swapping = false;
      pendingStart = position();
      dropAim();
      video.currentTime = pendingStart;
      if (wantPlaying) play();
      else setLoading(false);
    });
    h.recoverMediaError();
  }

  /* Drop the current stream and start a new one where playback stands, or `at`.
     `force` is for a quality change, which may replace a stream that is
     still starting. */
  function restartStream(force, at) {
    if (switching || (starting && !force)) return;
    var pos = at === undefined ? position() : at;
    /* A beacon, since the page may be on its way out. */
    if (streamId) beacon(stopUrl(streamId), unsaved());
    streamId = null;
    swapping = true;
    hideUpnext();
    holdFrame();
    destroyHls();
    startStream(pos);
  }

  function noteTrouble() { troubleAtPlayed = playedS; }

  /* The server dropped the stream; carry on with a new one, unless new
     streams keep going too before anything plays. */
  function streamGone() {
    if (starting) return;
    if (goneRestarts >= MAX_GONE_RESTARTS) { fail(); return; }
    goneRestarts++;
    noteTrouble();
    restartStream(false);
  }

  /* A 410 of the stream's. Replaced by a start of this page's own, one that reached the
     server late, it goes on as after any other. */
  function streamEnded(answer) {
    if (answer && answer.error === 'replaced' && answer.by !== pageId) streamReplaced();
    else streamGone();
  }

  /* The same title was started somewhere else. This stream's place is no longer
     the one to save. */
  function streamReplaced() {
    wantPlaying = false;
    swapping = true;
    leaveNative();
    hideUpnext();
    holdFrame();
    pendingStart = position();
    streamId = null;
    release();
    endAway(true);
    showMessage(MSG_REPLACED, playHere);
  }

  /* Go on from where the other one got to, where it has saved that. */
  var hereGeneration = null; // the generation that is asking it
  function playHere(known, unreached) {
    var gen = hereGeneration = ++generation;
    pressedPlay();
    swapping = true;         // a press starts nothing from this place meanwhile
    hideMessage();
    setLoading(true);
    (known === true ? Promise.resolve(null) : fetchPage(withNext(window.location.href, 'later')))
      .then(function (page) {
        var el = page && page.getElementById('player');
        var place = el ? parseFloat(el.getAttribute('data-place-s')) : NaN;
        if (gen !== generation || !(place >= 0) || place === placeS || sent[place]) return;
        placeS = place;
        /* Ended there with nothing to follow, it would end here at once and leave the player. */
        if (!next && !nextUnknown && place >= duration() - 1) return;
        pendingStart = within(place);
      })
      .catch(function (err) {
        /* From where this one stands, where that may not be newer than the server's. */
        if (gen !== generation || !unreached || !err.lost) return;
        generation++;
        unreached();
      })
      .then(function () { if (gen === generation) startOver(); });
  }

  /* The server's own failed answer; null where it is none of its own. */
  function answerOf(data) {
    var xhr = data.networkDetails;
    try {
      var text = xhr.responseType === 'arraybuffer' ? new TextDecoder().decode(xhr.response) : xhr.responseText;
      return JSON.parse(text);
    } catch (e) {
      return null;
    }
  }

  function codeOf(data) {
    var answer = answerOf(data);
    return answer && answer.error || null;
  }

  function retryAfterMs(data) {
    var s = parseInt(data.networkDetails.getResponseHeader('Retry-After'), 10);
    return Math.min(s > 0 ? s : 1, BUSY_MAX_S) * 1000;
  }

  function onHlsError(data) {
    var h = hls;
    var status = data.response ? data.response.code : undefined;
    /* The stream is the TV's too: taken by another page, or gone, it ends there as well. */
    if (status === 410) {
      streamEnded(answerOf(data));
      return;
    }
    /* What else hls.js left off loading while a TV plays is no trouble. */
    if (airplayed()) return;
    /* hls.js would ask for a refused segment again at once, six times over, before it
       calls the error fatal; for one the network lost, after waits of its own. */
    if (status === 429) {
      reached();
      stopWatching();
      if (noneTooLong()) { fail(MSG_BUSY); return; }
      h.stopLoad();
      setTimeout(function () { loadAgain(h, data.details); }, retryAfterMs(data));
      return;
    }
    /* Leaving the page cancels its requests too, before it says that it is left. */
    if (status === 0 || (fromProxy(status) && !codeOf(data))) {
      loseLoads(h, data.details);
      return;
    }
    if (/TimeOut$/.test(data.details)) {
      ifReached(function () {
        if (h !== hls) return;
        /* Also how a connection too slow to start at all shows. */
        if (stepsDown() && data.details === Hls.ErrorDetails.FRAG_LOAD_TIMEOUT && countSlow()) return;
        if (data.fatal) fatalError(data);
      }, function () {
        if (h === hls) loseLoads(h, data.details);
      });
      return;
    }
    if (status >= 500 && data.details === Hls.ErrorDetails.FRAG_LOAD_ERROR && !streamPlayed && !data.fatal &&
        ++failsInRow >= FAILS_IN_ROW) {
      h.stopLoad();
      fatalError(data);
      return;
    }
    if (data.fatal) fatalError(data);
  }

  function fatalError(data) {
    /* An original that has played is one this browser can play: only the picture
       itself failing says otherwise. */
    var undecodable = data.type === Hls.ErrorTypes.MEDIA_ERROR;
    if (playing === 'original' && !streamPlayed && (undecodable || !originalPlayed)) {
      // Only its picture failing says this browser does not decode that sort.
      if (undecodable) keepFailure(copiedKind, true);
      leaveOriginal();
      return;
    }
    /* Nothing above can play where the lowest step of Automatic's could not. */
    var noWayDown = adapts() && !streamPlayed && !lowerRows().length;
    if (mayRevert() && !noWayDown) {
      revertQuality();
      restartStream(true);
      return;
    }
    if (data.type === Hls.ErrorTypes.MEDIA_ERROR && !mediaRecoverUsed) {
      mediaRecoverUsed = true;
      noteTrouble();
      recoverMedia();
      return;
    }
    if (!fatalRestartUsed) {
      fatalRestartUsed = true;
      noteTrouble();
      restartStream(false);
      return;
    }
    if (playing === 'original') { leaveOriginal(); return; }
    // The original was left for a converted stream that never played and was not just too slow: another copy is the way on.
    if (leftSaid && !streamPlayed && !/TimeOut$/.test(data.details || '')) {
      release();
      showCopy(NOTE_NEITHER, retry);
      return;
    }
    fail();
  }

  /* Streams let go of that the server has not said it stopped, with the place to save. */
  var unstopped = [];

  function sendStop(old) {
    return MM.api.post(stopUrl(old.id), old.body).then(function () {
      unstopped = unstopped.filter(function (s) { return s !== old; });
    }).catch(function () { /* sent again later */ });
  }

  /* Let go of the stream, its place saved, or `at`, and of any the server has
     missed. Settles when it is done with them, or has had long enough. */
  function release(at) {
    if (streamId) unstopped.push({ id: streamId, key: item.rating_key, body: unsaved(at) });
    pendingStart = position();
    streamId = null;
    generation++;
    starting = false;
    startedAt = null;
    endLost();
    dropAim();
    stopRolling();
    destroyHls();
    return Promise.race([
      Promise.all(unstopped.map(sendStop)),
      new Promise(function (resolve) { setTimeout(resolve, STOP_WAIT_MS); }),
    ]);
  }

  function fail(text) {
    release();
    showMessage(text || MSG_FAILED, retry);
  }

  /* ---- progress ------------------------------------------------------- */

  /* The place to save, or null where the server has it already: saved again
     later, it could undo what the person has marked since. */
  function unsaved(at) {
    if (!streamId || !hasPlayed || anew !== null) return null;
    var body = { position_s: Math.round((at === undefined ? position() : at) * 10) / 10, played_s: Math.round(playedS) };
    if (JSON.stringify(body) === savedAs) return null;
    sent[body.position_s] = true;
    return body;
  }

  function withStream(body) {
    return { stream_id: streamId, position_s: body.position_s, played_s: body.played_s };
  }

  /* The last save, and those before it that are still under way; whether it was taken. */
  var saving = Promise.resolve(true);
  var endSaved;              // whether the save at the end was taken, once that is known
  function saveProgress() {
    var body = unsaved();
    if (!body) return streamId ? saving : Promise.resolve(false);
    var id = streamId;
    var before = saving;
    var mine = MM.api.post('/api/watch/progress', withStream(body)).then(function (data) {
      if (id === streamId) savedAs = JSON.stringify(body);
      if (id === streamId && data) heardLoud(data.loud);
      return true;
    }).catch(function (err) {
      if (err && err.status === 410 && id === streamId) {
        streamEnded({ error: err.error, by: err.data && err.data.by });
      }
      return false;
    });
    saving = before.then(function () { return mine; });
    return saving;
  }

  function beacon(url, body) {
    if (!navigator.sendBeacon) return;
    navigator.sendBeacon(url, body && new Blob([JSON.stringify(body)], { type: 'application/json' }));
  }

  function beaconProgress() {
    var body = unsaved();
    if (!body) return;
    beacon('/api/watch/progress', withStream(body));
  }

  /* On leave one beacon both saves the last position and stops the stream,
     so the stop cannot arrive first and leave the save with a 410. */
  function beaconStop() {
    unstopped.forEach(function (old) { beacon(stopUrl(old.id), old.body); });
    unstopped = [];
    if (!streamId) return;
    beacon(stopUrl(streamId), unsaved());
  }

  var seekSaveTimer = null;
  function saveAfterSeek() {
    clearTimeout(seekSaveTimer);
    seekSaveTimer = setTimeout(saveProgress, 1000);
  }

  setInterval(function () {
    /* In a drop saves would only pile up, unanswered. */
    if (!video.paused && !video.ended && !swapping && !lost) saveProgress();
  }, SAVE_EVERY_MS);

  /* ---- playback ------------------------------------------------------- */

  var ownPlay = false;       // the play event to come is the page's own
  var waitsForPress = false; // the browser would not start it: it waits for a press of Play
  var pressNote = null;      // the note that says so, while it shows
  var pressUndo = null;      // after a stop from the remote, what its Undo does, while the note offers it
  var UNDO_MS = 8000;        // as long as the remote offers its own Undo
  var undoTimer = null;
  var UNTIL_PRESSED = 2147483647; // the longest a timer waits: the note goes with the play
  /* Over the picture while it waits, where a thumb finds it on a phone as well. */
  var startBtn = document.createElement('button');
  startBtn.type = 'button';
  startBtn.className = 'player-start';
  startBtn.hidden = true;
  setName(startBtn, 'Play', 'Space');
  startBtn.appendChild(MM.dom.icon('i-play'));
  startBtn.addEventListener('click', function () { togglePlay(true); });
  video.parentNode.insertBefore(startBtn, video.nextSibling);
  function play() {
    wantPlaying = true;
    ownPlay = video.paused;
    var p = video.play();
    if (p && p.catch) {
      p.catch(function (err) {
        /* Refused until a press on this page, as Safari does on one opened without one: it waits
           at its place, its controls up, and says what to press. */
        if (err && err.name === 'NotAllowedError') refused();
      });
    }
  }
  function refused() {
    wantPlaying = false;
    setLoading(false);
    showPlayState();
    waitsForPress = true;
    showWait();
  }
  /* A card stands alone while it shows; one that goes by itself gives the ask for a press back.
     While it plays elsewhere there is nothing here to press Play for. */
  function showWait() {
    if (!waitsForPress || shown(els.message) || isAway()) return;
    startBtn.hidden = false;
    sayPress();
  }
  function hideWait() {
    if (!waitsForPress) return;
    startBtn.hidden = true;
    if (pressNote) window.UIFeedback.dismiss(pressNote);
    pressNote = null;
    pressUndo = null;
    clearTimeout(undoTimer);
  }
  /* Where it would carry on from, said again as that moves; a note gone meanwhile comes back. */
  function sayPress() {
    if (!waitsForPress || shown(els.message) || isAway() || !window.UIFeedback) return;
    var at = position();
    var text = at >= 1 ? 'Press Play to carry on from ' + fmt(at) + '.' : 'Press Play to start.';
    if (pressNote && pressNote.isConnected && !pressNote.classList.contains('is-leaving')) {
      var words = (pressNote.querySelector && pressNote.querySelector('.ui-toast__msg')) || pressNote;
      if (words.textContent !== text) words.textContent = text;
      return;
    }
    var opts = { variant: 'info', duration: UNTIL_PRESSED, stay: true };
    if (pressUndo) {
      opts.action = { label: 'Undo', onClick: undoStop };
      clearTimeout(undoTimer);
      undoTimer = setTimeout(endUndo, UNDO_MS);
    }
    pressNote = window.UIFeedback.toast(text, opts);
  }
  /* The TV just stopped from the remote plays it again from its place, and the page follows it
     there; one that did not take it is said by the remote, and the note comes back. */
  function undoStop() {
    var back = pressUndo;
    pressUndo = null;
    pressNote = null;
    clearTimeout(undoTimer);
    Promise.resolve(back && back()).then(function (tv) {
      if (tv && tv.play && isThis(tv.play)) {
        if (!away) followTv(tv);
      } else {
        sayPress();
      }
    });
  }
  /* Its time over, the note offers it no more: its button goes, and the note stays where it is. */
  function endUndo() {
    if (!pressUndo) return;
    pressUndo = null;
    var undo = pressNote && pressNote.isConnected && pressNote.querySelector('.ui-toast__action');
    if (!undo) {
      sayPress();
      return;
    }
    if (pressNote.contains(document.activeElement)) els.play.focus({ preventScroll: true });
    undo.remove();
    // Nor is it the newest Undo, which Ctrl+Z presses.
    pressNote.classList.remove('ui-toast--action', 'ui-toast--undo');
  }
  onVideo('seeked', sayPress);
  onVideo('play', function () {
    hideWait();
    waitsForPress = false;
  });

  /* Try again after an error. */
  function retry() {
    pressedPlay();
    startOver();
  }

  function startOver() {
    unstopped.forEach(sendStop);
    clearTrouble();
    wantPlaying = true;
    restartStream(true);
  }

  /* While the next-episode card counts down, or is held, the play key is the Play button. */
  function playKeyIsButton() { return (countdownTimer !== null || upnextHeld) && !shown(els.message); }
  var cancelFocusedByCard = false; // the card put the focus on its Cancel, not the person

  /* Space or K: after the end they hold the count, as the TV's Pause does, and then go on. Over
     the credits they pause those, which takes the card away. */
  function playKey() {
    if (countdownTimer !== null && video.ended && !shown(els.message)) holdCount();
    else togglePlay(playKeyIsButton());
  }

  function holdCount() {
    showUpnext(true);
    upnextHeld = true;
  }

  /* Where the next-episode card waits by itself only the Play button plays this one again. */
  function togglePlay(byButton) {
    if (onTv()) return;
    if (shown(els.message)) {
      /* A card came by itself: a press meant for the picture is not for it. */
      if (tryAgain && (byButton || els.messageActs.hidden)) tryAgain();
      return;
    }
    if (aimS !== null) land();
    /* Over the credits the button says Pause while they play: that pauses them, below. */
    var overPlaying = overCreditsCard() && !video.paused && !video.ended;
    if (byButton && (countdownTimer !== null || upnextHeld) && !overPlaying) {
      goOnFromHere(false);
      return;
    }
    /* A press on the picture stays with this one. */
    if (countdownTimer !== null && !byButton) {
      hideUpnext();
      return;
    }
    if (!byButton && upnextOpen()) return;
    if (swapping || (!hasPlayed && video.paused && !video.ended && root.classList.contains('is-loading'))) {
      /* No video to pause yet: the new stream starts the way this leaves it. */
      wantPlaying = !wantPlaying;
      if (holding) holding.pressed = true;
      if (wantPlaying) pressedPlay();
      showPlayState();
      return;
    }
    if (video.paused || video.ended) {
      pressedPlay();
      if (overThere()) { playAgain(); return; }
      if (!streamId && !starting) { wantPlaying = true; restartStream(false); return; }
      play();
    } else {
      wantPlaying = false;
      /* Not what its TV does when it lets go of it. */
      pausedHere = true;
      video.pause();
    }
  }

  /* Played to its end on a TV that then holds it no more. */
  function overThere() {
    return !!away && !!away.play && away.play.carriesOn && video.ended && !swapping;
  }

  function playAgain() {
    var end = position();
    leftEnd(0);
    wantPlaying = true;
    restartStream(false, 0);
    startAnew(end);
    render();
  }

  /* What ended at `end` is watched, and stays so until it plays again. */
  function startAnew(end) { if (anew === null) anew = end; }

  function within(t) {
    var d = duration();
    return Math.max(0, d > 0 ? Math.min(t, d - 1) : t);
  }

  function isLoaded(t) {
    var b = video.buffered;
    for (var i = 0; i < b.length; i++) {
      if (b.start(i) <= t && t < b.end(i)) return true;
    }
    return false;
  }

  function seekTo(t) {
    pressedPlay();
    askedInto(t);
    moveTo(t);
  }

  /* A place the person asked for: an intro or credits there are theirs to watch. */
  function askedInto(t) {
    var m = markerAt(within(t));
    if (m) m.kept = true;
  }

  function moveTo(t) {
    t = within(t);
    dropAim();
    lastTime = null;
    hideUpnext();
    leftEnd(t);
    if (video.readyState >= 1 && !(away && swapping)) {
      pendingStart = null;
      /* WebKit shows black until the place has loaded. */
      if (!isLoaded(t)) {
        holdFrame();
        heldForSeek = true;
      }
      personSeeks = true;
      nudged = false;
      video.currentTime = t;
    } else {
      /* Nothing loaded yet: move where the stream will start. */
      pendingStart = t;
      if (hls) {
        /* hls.js drops a startLoad that comes before the playlist. */
        hls.config.startPosition = t;
        hls.startLoad(t);
      }
      tryAtOnce();
    }
    render();
  }

  /* hls.js seeks to the start position once the video has loaded. */
  function settleStart() {
    if (pendingStart !== null && video.readyState >= 1 &&
        Math.abs(video.currentTime - pendingStart) < 1) {
      pendingStart = null;
    }
  }

  /* Presses move the bar at once and the video when they stop: a seek each would
     have Plex convert every place on the way. */
  var landTimer = null;

  function aimAt(t) {
    pressedPlay();
    askedInto(t);
    aimS = within(t);
    hideUpnext();
    leftEnd(aimS);
    clearTimeout(landTimer);
    landTimer = setTimeout(land, LAND_MS);
    if (hls && video.readyState < 1) hls.config.startPosition = aimS;
    render();
  }

  function land() { moveTo(aimS); }

  function dropAim() {
    clearTimeout(landTimer);
    aimS = null;
  }

  function skip(delta) { aimAt(position() + delta); }

  /* While a stream loads to play, the button shows it working, not a Pause
     that has nothing to pause yet; pressing it still means "don't play". */
  function showPlayState() {
    var loading = wantPlaying && root.classList.contains('is-loading');
    /* New tracks are a pause in the picture, not in the play: only the spinner over it says so. */
    var busy = loading && !trackHold;
    /* Ended is shown as such though the next episode counts down: Play there goes on to it. */
    var paused = shown(els.message) || (!loading && (video.ended || (video.paused && countdownTimer === null)));
    setName(els.play, paused ? 'Play' : 'Pause', 'Space');
    if (loading) els.play.setAttribute('aria-busy', 'true');
    else els.play.removeAttribute('aria-busy');
    var icon = els.play.querySelector('.ico');
    MM.dom.setIcon(icon, paused ? 'i-play' : 'i-pause');
    icon.toggleAttribute('hidden', busy);
    els.play.querySelector('.player-btn-ring').toggleAttribute('hidden', !busy);
    root.classList.toggle('is-paused', paused);
    paintAway();
    if (paused) showControls();
    else scheduleIdle();
  }

  /* Playing again, or moving within the episode, cancels the next-episode countdown: one that
     came in the credits, which play on under it, only by a move out of them. */
  ['play', 'playing', 'seeking'].forEach(function (name) {
    onVideo(name, function () {
      if (!overCreditsCard() || !inLastCredits(position())) hideUpnext();
    });
    onVideo(name, function () { leftEnd(position()); });
  });

  function onPlaying() {
    hasPlayed = true;
    anew = null;
    startedAt = null;
    startCame();
    stopWatching();
    stalled = false;
    if (streamId) {
      good = streamChoice;
      streamPlayed = true;
      if (playing === 'original' && !originalPlayed) keepFailure(copiedKind, false);
      if (playing === 'original') originalPlayed = true;
      /* Its place from here on is this stream's to save. */
      unstopped.forEach(function (old) { if (old.key === item.rating_key) old.body = null; });
    }
    if (swapNotice) {
      var said = window.UIFeedback && window.UIFeedback.toast(swapNotice, { variant: swapInfo ? 'info' : 'error' });
      // A notice that only tells stands over the controls, where the picture is not covered.
      if (said && swapInfo) said.classList.add('player-notice');
      swapNotice = null;
    }
    if (trackNotice) {
      trackNotice();
      trackNotice = null;
    }
    swapping = false;
    pendingStart = null;
    releaseOnceSeen();
    setLoading(false);
  }
  onVideo('playing', onPlaying);
  onVideo('play', function () {
    if (!ownPlay) noteActivity();
    ownPlay = false;
    wantPlaying = true;
    showPlayState();
  });
  onVideo('pause', function () {
    if (swapping) return;
    stopRolling();
    showPlayState();
    if (video.ended) return;
    /* Paused in the credits: the card comes again once they play on. */
    if (overCreditsCard()) {
      hideUpnext();
      creditsOffered = false;
    }
    noteActivity();
    if (!pausedHere) pausedThereAt = Date.now();
    pausedHere = false;
    wantPlaying = false;
    saveProgress();
  });
  onVideo('waiting', function () {
    setLoading(true);
    noteStall();
  });
  onVideo('canplay', function () {
    if (!video.paused) return;
    if (!wantPlaying && !swapping) releaseOnceSeen();
    setLoading(false);
  });
  onVideo('seeking', function () {
    /* The page's own step on a frozen start is no move: what it played still counts as played. */
    if (nudged) {
      nudged = false;
      lastTime = null;
      return;
    }
    /* A jump from where it played; hls.js only nudges. */
    var jumped = lastTime !== null && Math.abs(video.currentTime - lastTime) > 2;
    if (jumped) noteActivity();
    lastTime = null;
    stopRolling();
    /* What is wanted now may not be what was refused. */
    noneSince = null;
    showNotice();
    /* A message over a video that can be played is about its end; a nudge over a stalled one is
       not the person's, and leaves the card that the video stopped loading up. */
    if (streamId && !starting && !(lost && lost.stuck && !jumped)) {
      if (lost && lost.over) {
        lost.at = Date.now();
        goOnTrying();
      } else {
        hideMessage();
        tryAtOnce();
      }
    }
    /* A wait that a seek begins again may not be said again. */
    watchWait();
  });
  onVideo('seeked', function () {
    personSeeks = false;
    settleStart();
    if (heldForSeek && !swapping) releaseOnceSeen();
    saveAfterSeek();
  });
  onVideo('progress', render);
  onVideo('volumechange', function () {
    if (hasPlayed) noteActivity();
    showVolume();
    if (away) return;
    saveSetting(VOLUME_KEY, video.volume);
    saveSetting(MUTED_KEY, video.muted);
  });

  onVideo('timeupdate', function () {
    settleStart();
    var now = video.currentTime;
    /* Count only time that really played: a seek resets the mark, and a
       jump larger than a couple of seconds is not playback. */
    if (lastTime !== null && !video.paused && !video.seeking) {
      var delta = now - lastTime;
      if (delta > 0 && delta < 2) {
        playedS += delta;
        rolling = true;
        backRounds = 0;
        playedOn(lastTime, now);
        playedInCredits(lastTime, now);
      }
    }
    /* Emptied for a new stream the video stands at 0: from there to its start is no jump. */
    lastTime = pendingStart !== null ? null : now;
    if (playedS - troubleAtPlayed >= CALM_PLAYED_S) clearTrouble();
    maybeStepUp();
    render();
  });

  /* WebKit can freeze what hls.js plays after a seek made as it starts (hls.js makes one over a
     gap at a film's start): it says it plays and waits for nothing, and the playhead stays still
     with plenty loaded past it (video-dev/hls.js#8177). No `waiting` comes, so the page looks for
     itself: a step on, as hls.js steps on a stall of its own, sets it going again. Twice a
     stream at most, until a minute of it has played. */
  var FROZEN_MS = 1500;
  var nudges = 0;            // steps on given since the stream was attached
  var nudgedAtPlayed = 0;    // playedS then, or at the last step forgiven
  var nudged = false;        // the seek to come is that step
  var personSeeks = false;   // a seek of the person's is on its way
  var seenS = -1, movedAt = 0;
  function frozen() {
    if (!hls || video !== local || nudges >= 2 || !wantPlaying || local.paused || local.ended || swapping ||
        airplayed() || isAway() || dragging || aimS !== null || personSeeks) return false;
    /* A start seek that hangs brings no seeked or timeupdate to settle it. */
    settleStart();
    if (pendingStart !== null) return false;
    if (!local.seeking && local.readyState < 3) return false;
    var b = local.buffered, at = local.currentTime;
    for (var i = 0; i < b.length; i++) if (b.start(i) <= at + 1 && b.end(i) > at + 2) return true;
    return false;
  }
  setInterval(function () {
    var at = local.currentTime;
    if (playedS - nudgedAtPlayed > 60) { nudges = 0; nudgedAtPlayed = playedS; }
    if (at !== seenS || !frozen()) {
      seenS = at;
      movedAt = Date.now();
      return;
    }
    if (Date.now() - movedAt < FROZEN_MS) return;
    nudges += 1;
    movedAt = Date.now();
    nudged = true;
    local.currentTime = at + hls.config.nudgeOffset;
  }, 500);

  onVideo('ended', function () {
    /* Presses that led back from the end are to be followed; ones that led on have been. */
    if (aimS !== null && aimS < duration() - 1) {
      land();
      return;
    }
    dropAim();
    render();
    endSaved = saveProgress();
    watchedHere();
    showSkip();
    atEnd();
    showPlayState();
  });

  /* ---- seek bar ------------------------------------------------------- */

  function fmt(s) {
    s = Math.max(0, Math.floor(s));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var sec = s % 60;
    var mm = h ? (m < 10 ? '0' + m : '' + m) : '' + m;
    return (h ? h + ':' : '') + mm + ':' + (sec < 10 ? '0' + sec : sec);
  }

  var dragS = 0;

  function render() {
    var d = duration();
    var pos = dragging ? dragS : position();
    var pct = d > 0 ? Math.min(100, (pos / d) * 100) : 0;
    els.played.style.width = pct + '%';
    els.thumb.style.left = pct + '%';
    els.elapsed.textContent = fmt(pos);
    els.remaining.textContent = (d - pos < 1 ? '' : '-') + fmt(d - pos);
    els.seek.setAttribute('aria-valuenow', String(Math.round(pos)));
    showSkip();
    offerNextAtCredits();
    lookAgain();
    var chapter = showChapter(pos);
    els.seek.setAttribute('aria-valuetext', fmt(pos) + ' of ' + fmt(d) + (chapter ? ', ' + chapterLabel(chapter) : ''));

    var end = 0;
    var b = video.buffered;
    for (var i = 0; i < b.length; i++) {
      if (b.start(i) <= video.currentTime + 0.5 && b.end(i) >= video.currentTime) end = b.end(i);
    }
    els.buffered.style.width = (d > 0 ? Math.min(100, (end / d) * 100) : 0) + '%';
  }

  function seekTimeAt(clientX) {
    var rect = els.seek.getBoundingClientRect();
    var frac = rect.width > 0 ? (clientX - rect.left) / rect.width : 0;
    return Math.max(0, Math.min(1, frac)) * duration();
  }

  /* ---- chapters, intro and credits ------------------------------------ */

  /* They belong to the video: a later stream of it that comes without them takes none away. */
  function takeMarks(data) {
    if (!markers.length) markers = data.markers || [];
    if (!chapters.length && data.chapters && data.chapters.length > 1) {
      chapters = data.chapters;
      buildChapters();
    }
    drawMarks();
    render();
    // The credits are what the countdown to what follows hangs on: if it is still unknown, ask again.
    if (nextPending) askNext();
  }

  function addMark(className, fromS, toS) {
    var d = duration();
    var mark = document.createElement('span');
    mark.className = className;
    mark.style.left = (fromS / d) * 100 + '%';
    if (toS) mark.style.width = ((toS - fromS) / d) * 100 + '%';
    els.marks.appendChild(mark);
  }

  function drawMarks() {
    els.marks.textContent = '';
    var d = duration();
    if (!(d > 0)) return;
    var width = els.seek.getBoundingClientRect().width;
    var px = function (s) { return (s / d) * width; };
    markers.forEach(function (m) {
      // Where the bar itself ends, a band is not cut off.
      addMark('player-band' + (px(m.start_s) < BAND_CUT_PX ? ' is-first' : '') + (px(d - m.end_s) < BAND_CUT_PX ? ' is-last' : ''),
        m.start_s, m.end_s);
    });
    var edges = [];
    markers.forEach(function (m) { edges.push(px(m.start_s), px(m.end_s)); });
    var last = 0;
    var mask = '#000 0';
    chapters.forEach(function (c) {
      var at = px(c.start_s);
      var x = at;
      var near = GAP_APART_PX;
      edges.forEach(function (e) {
        if (Math.abs(e - at) >= near) return;
        near = Math.abs(e - at);
        x = e;
      });
      if (x - last < GAP_APART_PX || width - x < GAP_APART_PX) return;
      last = x;
      mask += ', #000 ' + (x - 1).toFixed(1) + 'px, transparent ' + (x - 1).toFixed(1) + 'px ' + (x + 1).toFixed(1) + 'px, #000 ' + (x + 1).toFixed(1) + 'px';
    });
    /* Cut out of each layer of the bar, so that what is behind shows through on both sides of the thumb. */
    var track = els.marks.parentNode;
    track.style.setProperty('--cuts', last ? 'linear-gradient(90deg, ' + mask + ')' : 'none');
    track.style.setProperty('--seek-w', width + 'px');
  }
  window.addEventListener('resize', drawMarks);
  onVideo('durationchange', drawMarks);

  /* The last of a sorted list that has started by `t`. */
  function startedBy(list, t) {
    return list.filter(function (x) { return x.start_s <= t; }).pop();
  }

  /* A chapter Plex named only by its number says where it stands among them. */
  function chapterLabel(c) {
    return /^Chapter \d+$/.test(c.title) ? c.title + ' of ' + chapters.length : c.title;
  }

  function markerAt(t) {
    var m = startedBy(markers, t);
    return m && t < m.end_s - 1 ? m : null;
  }

  /* Each chapter a row: its picture, or a tile with its number until one comes, its title and
     where it starts. The rows' classes are their own, not the player's. */
  function buildChapters() {
    chapterShown = null;
    els.chapters.hidden = !chapters.length;
    els.chapterMenu.textContent = '';
    Object.keys(thumbs || {}).forEach(function (n) { if (thumbs[n].url) URL.revokeObjectURL(thumbs[n].url); });
    thumbs = {};
    thumbQueue = [];
    thumbsBusy = 0;
    if (thumbsSeen) thumbsSeen.disconnect();
    thumbsSeen = null;
    addTitle(els.chapterMenu, 'Chapters');
    var list = addList(els.chapterMenu);
    list.classList.add('chapter-list');
    chapters.forEach(function (c, i) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chapter-row';
      btn.setAttribute('role', 'menuitemradio');
      btn.setAttribute('data-chapter', String(i));
      var pic = document.createElement('span');
      pic.className = 'chapter-thumb';
      pic.setAttribute('data-n', String(i + 1));
      var img = document.createElement('img');
      img.alt = '';
      img.decoding = 'async';
      img.hidden = true;
      img.addEventListener('load', function () { img.classList.add('is-loaded'); });
      pic.appendChild(img);
      btn.appendChild(pic);
      var text = document.createElement('span');
      text.className = 'chapter-text';
      addSpan(text, 'chapter-title', c.title);
      addSpan(text, 'chapter-time', fmt(c.start_s));
      btn.appendChild(text);
      list.appendChild(btn);
    });
  }

  /* The menu opens on the chapter that plays, in the middle of the list where it can be; the rows
     from the first in view rise one after another. Their pictures are asked for as they show. */
  function openChapters() {
    var list = els.chapterMenu.querySelector('.chapter-list');
    var rowsOf = els.chapterMenu.querySelectorAll('[data-chapter]');
    var at = rowsOf[chapters.indexOf(showChapter(position()))];
    if (at && list.clientHeight) list.scrollTop = chapterScroll(list, rowsOf, at);
    var first = -1;
    rowsOf.forEach(function (row, i) {
      if (first < 0 && row.offsetTop + row.offsetHeight > list.scrollTop) first = i;
      row.style.setProperty('--i', String(first < 0 ? 0 : Math.min(8, i - first)));
    });
    if (thumbsSeen) return;
    if (!window.IntersectionObserver) {
      rowsOf.forEach(function (row) { wantThumb(+row.getAttribute('data-chapter')); });
      return;
    }
    thumbsSeen = new window.IntersectionObserver(function (seen) {
      seen.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        thumbsSeen.unobserve(entry.target);
        wantThumb(+entry.target.getAttribute('data-chapter'));
      });
    }, { root: list, rootMargin: '120px 0px' });
    rowsOf.forEach(function (row) { thumbsSeen.observe(row); });
  }

  /* Near the middle of the list for the chapter that plays, clear of the fades at the list's ends,
     with only the foot of the row above under the top one, never the first line of a row; else
     on the top edge of a row. */
  var CHAPTER_FADE_PX = 28;  /* .player-menu-list's fade at an end with more */
  function chapterScroll(list, rowsOf, at) {
    var middle = at.offsetTop - (list.clientHeight - at.offsetHeight) / 2;
    var end = list.scrollHeight - list.clientHeight;
    var near = function (ys) {
      return ys.reduce(function (top, y) { return top === null || Math.abs(y - middle) < Math.abs(top - middle) ? y : top; }, null);
    };
    var tops = Array.prototype.map.call(rowsOf, function (row, i) { return i ? row.offsetTop : 0; });
    var fadesATop = function (y) {
      return y > 1 && tops.some(function (t) { return t > y - CHAPTER_FADE_PX && t < y + CHAPTER_FADE_PX; });
    };
    var clear = function (y) {
      var from = y > 1 ? y + CHAPTER_FADE_PX : y;
      var to = y + list.clientHeight - (y < end - 1 ? CHAPTER_FADE_PX : 0);
      return at.offsetTop >= from && at.offsetTop + at.offsetHeight <= to && !fadesATop(y);
    };
    var tails = tops.map(function (t) { return Math.max(0, t - CHAPTER_FADE_PX); }).concat([Math.max(0, end)]);
    var top = near(tails.filter(function (y) { return y <= end && clear(y); }));
    if (top === null) {
      top = near(tops.filter(function (y) { return y <= end && y <= at.offsetTop && y + list.clientHeight >= at.offsetTop + at.offsetHeight; }));
    }
    return top === null ? Math.max(0, middle) : top;
  }

  function wantThumb(n) {
    if (thumbs[n]) return;
    thumbs[n] = { tries: 0, own: !!chapters[n].has_thumb };
    thumbQueue.push(n);
    nextThumb();
  }

  /* The chapter's own picture; where it has none, the bar's frame of its start; else nothing. */
  function thumbUrl(n) {
    var base = '/api/watch/stream/' + encodeURIComponent(streamId) + '/';
    if (thumbs[n].own) return base + 'chapter/' + n + '.jpg';
    if (!previews) return null;
    return base + 'preview/' + Math.min(previews.count - 1, Math.floor(chapters[n].start_s / previews.interval_s));
  }

  /* While the stream starts again they wait for the new one. */
  function nextThumb() {
    if (!streamId) return;
    while (thumbsBusy < THUMBS_AT_ONCE && thumbQueue.length) loadThumb(thumbQueue.shift());
  }

  function loadThumb(n) {
    var url = thumbUrl(n);
    if (!url) { thumbs[n] = { none: true }; return; }
    var mine = thumbs;
    var from = streamId;
    thumbsBusy++;
    fetch(url, { credentials: 'same-origin' })
      .then(function (resp) {
        if (mine !== thumbs) return;
        if (resp.ok) return resp.blob().then(function (blob) { if (mine === thumbs) putThumb(n, URL.createObjectURL(blob)); });
        if (resp.status === 429) throw new Error('busy');
        // Of a stream that has ended: asked of the one that follows.
        if (from !== streamId) thumbQueue.unshift(n);
        // Not there: the frame of the bar, then the tile.
        else if (thumbs[n].own) { thumbs[n].own = false; thumbQueue.unshift(n); } else thumbs[n] = { none: true };
      })
      .catch(function () {
        if (mine !== thumbs || ++thumbs[n].tries >= THUMB_TRIES) { if (mine === thumbs) thumbs[n] = { none: true }; return; }
        setTimeout(function () { if (mine === thumbs) { thumbQueue.push(n); nextThumb(); } }, THUMB_RETRY_MS);
      })
      .then(function () {
        if (mine !== thumbs) return;
        thumbsBusy--;
        nextThumb();
      });
  }

  function putThumb(n, url) {
    thumbs[n] = { url: url };
    var row = els.chapterMenu.querySelector('[data-chapter="' + n + '"]');
    var img = row && row.querySelector('img');
    if (!img) return;
    img.src = url;
    img.hidden = false;
  }

  /* Name the chapter at `t` on its button and tick it in its menu. */
  function showChapter(t) {
    var c = startedBy(chapters, t) || chapters[0];
    if (!c || c === chapterShown) return c;
    chapterShown = c;
    els.chapterName.textContent = chapterLabel(c);
    setName(els.chapterBtn, 'Chapters: ' + chapterLabel(c));
    var at = String(chapters.indexOf(c));
    els.chapterMenu.querySelectorAll('[data-chapter]').forEach(function (btn) {
      btn.setAttribute('aria-checked', btn.getAttribute('data-chapter') === at ? 'true' : 'false');
    });
    return c;
  }

  els.chapterMenu.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-chapter]');
    if (!btn) return;
    closeMenus(true);
    seekTo(chapters[+btn.getAttribute('data-chapter')].start_s);
  });

  /* ---- skip intro and credits ----------------------------------------- */

  var skipTimer;

  function showSkip() {
    var over = video.ended || switching || onTv() || opening() || (els.ask && els.ask.open) || (els.upnext && !els.upnext.hidden);
    var m = !shown(els.message) && !over ? markerAt(position()) : null;
    if (m !== skipMarker) offerSkip(m);
    countSkip();
  }

  function offerSkip(m) {
    skipMarker = m;
    stopCount();
    if (!m && els.skip === document.activeElement) els.play.focus();
    if (!m) {
      clearTimeout(skipTimer);
      els.skip.classList.remove('is-quiet');
      leave(els.skip);
      return;
    }
    show(els.skip);
    labelSkip();
  }

  function labelSkip() {
    var m = skipMarker;
    var label = endsEpisode(m) ? 'Next episode' : 'Skip ' + MARKER_NAMES[m.kind].toLowerCase();
    els.skipText.textContent = label;
    els.skip.setAttribute('title', label + ' (S)');
    els.skip.classList.remove('is-quiet');
    keepOffSkip();
    clearTimeout(skipTimer);
    skipTimer = setTimeout(function () { els.skip.classList.add('is-quiet'); }, SKIP_SHOWN_MS);
  }

  /* Not the credits that end the title: the next episode's card is for those. */
  function countsDown(m) {
    var d = duration();
    return m.kind === 'intro' || !(m.final || (d > 0 && m.end_s >= d - 1));
  }

  /* The count runs on the video's own time, so a pause holds it. One too short for a count of 2
     leaves the button to press. */
  function countSkip() {
    var m = skipMarker;
    if (!m || m.kept || !autoSkip || !countsDown(m)) {
      if (skipCount) { stopCount(); if (m) labelSkip(); }
      return;
    }
    var t = position();
    if (!skipCount) {
      var n = Math.min(SKIP_COUNT_S, Math.floor(m.end_s - 1.5 - t));
      if (n < 2) return;
      skipCount = { from: t, n: n };
      clearTimeout(skipTimer);
      els.skip.classList.remove('is-quiet');
      els.skip.classList.add('is-counting');
      els.skip.setAttribute('title', 'Keep watching (Esc)');
      els.upnextStatus.textContent = 'Skipping ' + MARKER_NAMES[m.kind].toLowerCase() + ' in ' + n +
        ' seconds. Press Cancel to keep watching.';
    }
    var left = skipCount.n - (t - skipCount.from);
    if (left <= 0) {
      m.kept = true;
      stopCount();
      seekTo(m.end_s);
      return;
    }
    els.skipText.textContent = 'Skipping ' + MARKER_NAMES[m.kind].toLowerCase() + ' in ' + Math.ceil(left) + ' · Cancel';
    els.skipFill.style.setProperty('--skip-done', Math.min(1, 1 - left / skipCount.n).toFixed(3));
  }

  function stopCount() {
    if (!skipCount) return;
    skipCount = null;
    els.skip.classList.remove('is-counting');
    els.skipFill.style.setProperty('--skip-done', '0');
  }

  /* A press during the count keeps the intro or credits playing, the button there to skip them. */
  function keepSkip() {
    skipMarker.kept = true;
    stopCount();
    labelSkip();
    els.upnextStatus.textContent = 'Not skipped.';
  }

  /* Only the last credits lead on; a scene may follow the others. */
  function endsEpisode(m) { return !!next && m.kind === 'credits' && m.final; }

  /* A TV on which this one waits to follow another has it wait no more. */
  function watchedHere() { if (playOn && !away) playOn.watched(String(item.rating_key)); }

  function countsWatched(t) {
    var credits = lastCredits();
    return duration() > 0 && t >= Math.min(WATCHED_FROM * duration(), credits ? credits.start_s : Infinity);
  }

  function skipOn() {
    if (skipCount) keepSkip();
    else skipNow();
  }

  function skipNow() {
    if (!skipMarker) return;
    stopCount();
    if (!endsEpisode(skipMarker)) {
      seekTo(skipMarker.end_s);
      return;
    }
    goOnFromHere(false);
  }
  els.skip.addEventListener('click', skipOn);

  /* The next episode, this one saved as at its end where it has not played to it, so that it
     counts as watched. */
  function goOnFromHere(byItself) {
    if (video.ended) {
      goNext(byItself);
      return;
    }
    watchedHere();
    goNext(byItself, duration());
  }

  /* ---- frame preview -------------------------------------------------- */

  function takePreviews(data) {
    previews = data && data.interval_s > 0 ? data : null;
    missing = {};
    missingInRow = 0;
  }

  var bubbleS = 0;           // the time it shows
  var peekTimer = null;
  var frameWanted = null;
  var frameShown = null;
  var frameAskedAt = -Infinity;
  var frameBusy = false;
  var frameBlocked = false;  // Plex or the server asked for a rest
  var frameBackoff = FRAME_BACKOFF_MS;
  var frameTimer = null;

  /* The frame and time under the pointer, over the bar. The bar itself and
     what it tells a screen reader stay at what is playing. */
  function pointBubble(clientX) {
    clearTimeout(peekTimer);
    showBubble(seekTimeAt(clientX), !dragging);
  }

  /* Where a key on the bar led, for a moment. */
  function peekBubble() {
    showBubble(position(), false);
    clearTimeout(peekTimer);
    peekTimer = setTimeout(hideBubble, PEEK_MS);
  }

  function showBubble(t, marked) {
    var d = duration();
    if (!(d > 0)) return;
    bubbleS = t;
    if (!shown(els.bubble)) {
      els.frameImg.hidden = true;
      frameShown = null;
    }
    show(els.bubble);
    els.seekHover.hidden = !marked;
    var chapter = startedBy(chapters, t);
    var marker = markerAt(t);
    els.bubbleTitle.textContent = chapter ? chapterLabel(chapter) : '';
    els.bubbleTitle.hidden = !chapter;
    els.bubbleTime.textContent = fmt(t) + (marker ? ' · ' + MARKER_NAMES[marker.kind] : '');
    wantFrame(t);
    placeBubble(t / d);
  }

  function placeBubble(frac) {
    var rect = els.seek.getBoundingClientRect();
    var half = els.bubble.offsetWidth / 2;
    var x = Math.min(frac * rect.width, window.innerWidth - BUBBLE_EDGE - half - rect.left);
    x = Math.max(x, BUBBLE_EDGE + half - rect.left);
    els.bubble.style.transform = 'translateX(' + Math.round(x - half) + 'px)';
    /* At the ends of the bar the words go on with the pointer, as far as the frame reaches. */
    var room = half - els.bubbleText.offsetWidth / 2;
    var ahead = Math.max(-room, Math.min(room, frac * rect.width - x));
    els.bubbleText.style.transform = 'translateX(' + Math.round(ahead) + 'px)';
    els.seekHover.style.width = frac * 100 + '%';
  }

  function hideBubble() {
    clearTimeout(peekTimer);
    leave(els.bubble);
    els.seekHover.hidden = true;
  }

  function wantFrame(t) {
    els.frame.hidden = !previews;
    if (!previews) return;
    frameWanted = Math.min(previews.count - 1, Math.floor(t / previews.interval_s));
    paintFrame();
    askFrame();
  }

  /* The frame wanted, or the nearest there is. */
  function paintFrame() {
    var near = frameOrder.slice().sort(function (a, b) {
      return Math.abs(a - frameWanted) - Math.abs(b - frameWanted);
    })[0];
    els.frame.classList.toggle('is-stale', near !== frameWanted && !missing[frameWanted]);
    if (near === undefined) return;
    frameOrder.splice(frameOrder.indexOf(near), 1);
    frameOrder.push(near);
    if (near === frameShown) return;
    frameShown = near;
    els.frameImg.src = frames[near];
    els.frameImg.hidden = false;
  }

  /* The first at once, then one now and again while the pointer moves, and where it rests. */
  function askFrame() {
    if (frameTimer !== null || frameBusy || haveFrame()) return;
    var wait = frameAskedAt + FRAME_EVERY_MS - Date.now();
    if (wait <= 0) loadFrame();
    else frameTimer = setTimeout(function () { frameTimer = null; loadFrame(); }, wait);
  }

  function haveFrame() { return frames[frameWanted] || missing[frameWanted]; }

  /* One request at a time, for the frame wanted by then. */
  function loadFrame() {
    if (frameBusy || frameBlocked || !shown(els.bubble) || !previews || !streamId || haveFrame()) return;
    var n = frameWanted;
    var id = streamId;
    var mine = frames;
    frameBusy = true;
    frameAskedAt = Date.now();
    fetch('/api/watch/stream/' + encodeURIComponent(id) + '/preview/' + n, { credentials: 'same-origin' })
      .then(function (resp) {
        if (resp.ok) return resp.blob().then(function (blob) { if (mine === frames) keepFrame(n, blob); });
        if (resp.status !== 404 && resp.status !== 410) throw new Error(String(resp.status));
        if (id !== streamId || !previews) return;
        /* The stream is gone, or has none: the next one may have them. */
        if (resp.status === 410) noPreviews();
        else missFrame(n);
      })
      .catch(function () {
        frameBlocked = true;
        setTimeout(function () { frameBlocked = false; loadFrame(); }, frameBackoff);
        frameBackoff = Math.min(frameBackoff * 2, FRAME_BACKOFF_MAX_MS);
      })
      .then(function () {
        frameBusy = false;
        askFrame();
      });
  }

  function keepFrame(n, blob) {
    frames[n] = URL.createObjectURL(blob);
    frameOrder.push(n);
    frameBackoff = FRAME_BACKOFF_MS;
    missingInRow = 0;
    paintFrame();
    if (frameOrder.length > FRAMES_KEPT) {
      var old = frameOrder.shift();
      URL.revokeObjectURL(frames[old]);
      delete frames[old];
    }
  }

  /* One that is missing says nothing of the others. */
  function missFrame(n) {
    missing[n] = true;
    if (n < previews.count - LAST_FRAMES) missingInRow++;
    if (missingInRow > 1) noPreviews();
    else paintFrame();
  }

  function dropFrames() {
    Object.keys(frames || {}).forEach(function (n) { URL.revokeObjectURL(frames[n]); });
    frames = {};
    frameOrder = [];
    frameShown = null;
  }

  function noPreviews() {
    previews = null;
    if (shown(els.bubble)) showBubble(bubbleS, !els.seekHover.hidden);
  }
  els.frameImg.addEventListener('error', noPreviews);

  /* ---- seeking on the bar --------------------------------------------- */

  els.seek.addEventListener('pointerdown', function (e) {
    if (e.button !== undefined && e.button !== 0) return;
    dragging = true;
    els.seek.classList.add('is-dragging');
    if (els.seek.setPointerCapture) els.seek.setPointerCapture(e.pointerId);
    dragS = seekTimeAt(e.clientX);
    render();
    pointBubble(e.clientX);
    e.preventDefault();
  });
  els.seek.addEventListener('pointermove', function (e) {
    if (!dragging && e.pointerType === 'touch') return;
    if (dragging) {
      dragS = seekTimeAt(e.clientX);
      render();
    }
    pointBubble(e.clientX);
    showControls();
  });
  els.seek.addEventListener('pointerleave', function (e) {
    if (dragging) return;
    /* WebKit says it as a click lets go of the bar, the mouse still on it. */
    if (e.pointerType === 'mouse' && els.seek.contains(document.elementFromPoint(e.clientX, e.clientY))) return;
    hideBubble();
    scheduleIdle();
  });
  function endDrag(e, commit) {
    if (!dragging) return;
    dragging = false;
    els.seek.classList.remove('is-dragging');
    /* A mouse that is still on the bar goes on showing the frame under it. */
    if (e.pointerType === 'touch' || !commit) hideBubble();
    else els.seekHover.hidden = !shown(els.bubble);
    if (commit) seekTo(seekTimeAt(e.clientX));
    else render();
    scheduleIdle();
  }
  els.seek.addEventListener('pointerup', function (e) { endDrag(e, true); });
  els.seek.addEventListener('pointercancel', function (e) { endDrag(e, false); });
  els.seek.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'Home') aimAt(0);
    else if (e.key === 'End') aimAt(duration());
    else if (e.key === 'ArrowUp') skip(SKIP_S);
    else if (e.key === 'ArrowDown') skip(-SKIP_S);
    else if (e.key === 'PageUp') skip(PAGE_S);
    else if (e.key === 'PageDown') skip(-PAGE_S);
    else return;
    e.preventDefault();
    peekBubble();
  });

  /* ---- buttons -------------------------------------------------------- */

  els.play.addEventListener('click', function () { togglePlay(true); });
  els.retry.addEventListener('click', function () { tryAgain(); });
  els.back10.addEventListener('click', function () { skip(-SKIP_S); });
  els.fwd10.addEventListener('click', function () { skip(SKIP_S); });

  function showVolume() {
    var silent = video.muted || video.volume === 0;
    var there = away && away.play ? ' the TV' : '';
    setName(els.mute, (silent ? 'Unmute' : 'Mute') + there, 'M');
    els.volume.setAttribute('aria-label', there ? 'TV volume' : 'Volume');
    MM.dom.setIcon(els.mute.querySelector('.ico'), silent ? 'i-volume-xmark' : 'i-volume-high');
    var level = video.muted ? 0 : video.volume;
    els.volume.value = level;
    els.volume.setAttribute('aria-valuetext', video.muted ? 'Muted' : Math.round(level * 100) + '%');
    els.volume.style.setProperty('--fill', level * 100 + '%');
  }
  function toggleMute() {
    video.muted = !video.muted;
    if (!video.muted && video.volume === 0) video.volume = 1;
  }
  els.mute.addEventListener('click', toggleMute);

  /* Where it plays, the volume is the TV's own remote's. */
  function noVolume() { return root.classList.contains('has-no-volume'); }

  /* A step of the volume from the keys, shown on the slider for a moment even where it has no room. */
  var nudgeTimer = null;
  function stepVolume(delta) {
    var level = Math.min(1, Math.max(0, Math.round((video.volume + delta) * 100) / 100));
    video.volume = level;
    /* Muted, the step starts from the level that was set aside; nothing shows as unmuted at 0. */
    video.muted = level === 0;
    var control = els.volume.parentNode;
    control.classList.add('is-nudged');
    clearTimeout(nudgeTimer);
    nudgeTimer = setTimeout(function () { control.classList.remove('is-nudged'); }, NUDGE_MS);
  }
  /* Dragged to nothing it mutes, at the volume there was before the drag. */
  var volumeBefore = null;
  els.volume.addEventListener('input', function () {
    if (volumeBefore === null) volumeBefore = video.volume;
    var level = parseFloat(els.volume.value);
    video.muted = level === 0;
    video.volume = level || volumeBefore;
  });
  els.volume.addEventListener('change', function () { volumeBefore = null; });

  els.qualityMenu.addEventListener('click', function (e) {
    if (e.target.closest('[data-autoplay]')) { toggleAutoplay(); return; }
    var btn = e.target.closest('[data-quality]');
    if (!btn) return;
    closeMenus(true);
    chooseQuality(btn.getAttribute('data-quality'));
  });

  /* ---- menus ---------------------------------------------------------- */

  /* Back closes what lies over the film, a view of the chooser at a time, and plays it on. */
  function onBack(close) {
    var feedback = window.UIFeedback;
    return feedback && feedback.onBack ? feedback.onBack(close) : function (done) { if (done) done(); };
  }

  var menuHeld = null;       // gives up the open menu's history entry
  var keysHeld = null;
  var sheetHeld = null;      // the Play on sheet's
  var viewsHeld = [];        // the chooser's, one a view

  function holdViews(views) {
    while (viewsHeld.length < views) viewsHeld.push(onBack(function () { chooser.back(); }));
    while (viewsHeld.length > views) viewsHeld.pop()();
  }

  /* A way out of the page from what lies over it waits for the history to be in line: Back from
     where it leads would else come to the player twice. */
  function leaveOver(go) {
    var after = onBack(function () {});
    closeMenus();
    if (keysHeld) hideKeys();
    if (playOn && playOn.isOpen()) playOn.close();
    if (sheetHeld) { sheetHeld(); sheetHeld = null; }
    after(go);
  }

  /* Close every menu; with `refocus`, put focus back on the trigger of the one that was open. */
  function closeMenus(refocus) {
    if (chooser && chooser.isOpen()) chooser.close(refocus);
    var opened = openTrigger();
    if (!opened) return;
    if (menuHeld) menuHeld();
    menuHeld = null;
    opened.setAttribute('aria-expanded', 'false');
    if (refocus) opened.focus();
    leave(opened.parentNode.querySelector('.player-menu'));
  }
  /* A menu that opens from its control near either side of a narrow window would open past it:
     it is moved in, as far as it must, clear of a notch too. In a short window it stops short of
     the title above it, though never shorter than a few rows where the window has room for them. */
  function keepInside(menu) {
    menu.style.marginRight = '';
    menu.style.maxHeight = '';
    if (!window.getComputedStyle || window.getComputedStyle(menu).position !== 'absolute') return;
    var safe = window.getComputedStyle(root);
    var edge = MENU_EDGE + (parseFloat(safe.getPropertyValue('--player-safe-left')) || 0);
    var end = window.innerWidth - MENU_EDGE - (parseFloat(safe.getPropertyValue('--player-safe-right')) || 0);
    var box = menu.getBoundingClientRect();
    if (box.left < edge) menu.style.marginRight = (box.left - edge) + 'px';
    else if (box.right > end) menu.style.marginRight = Math.min(box.right - end, box.left - edge) + 'px';
    if (menu.closest('.player-top') || !menu.offsetParent) return;
    var head = 0;
    Array.prototype.forEach.call(q('.player-top').children, function (el) {
      if (el.getClientRects().length) head = Math.max(head, el.getBoundingClientRect().bottom);
    });
    /* Its place in the layout, not where its opening animation has it now. */
    var top = menu.offsetParent.getBoundingClientRect().top + menu.offsetTop;
    var foot = top + menu.offsetHeight;
    // The few rows it keeps may cover the title, never reach past the top of the window.
    if (head && top < head + MENU_EDGE) menu.style.maxHeight = Math.max(Math.min(MENU_MIN_H, foot - MENU_EDGE), foot - head - MENU_EDGE) + 'px';
  }
  function openTrigger() { return root.querySelector('[data-menu-trigger][aria-expanded="true"]'); }
  function menuOpen() { return !!openTrigger() || !!(chooser && chooser.isOpen()); }

  function focusMenu(menu) {
    var first = menu.querySelector('[aria-checked="true"]') || menu.querySelector('button');
    if (first) first.focus();
  }

  /* Arrow keys, Home and End move between the items of the open menu. */
  function moveInMenu(key) {
    var items = openTrigger().parentNode.querySelectorAll('.player-menu-item, .chapter-row');
    var at = Array.prototype.indexOf.call(items, document.activeElement);
    var to;
    if (key === 'Home') to = 0;
    else if (key === 'End') to = items.length - 1;
    else if (key === 'ArrowDown') to = at < 0 ? 0 : (at + 1) % items.length;
    else to = at < 0 ? items.length - 1 : (at - 1 + items.length) % items.length;
    items[to].focus();
  }

  root.addEventListener('click', function (e) {
    var trigger = e.target.closest('[data-menu-trigger]');
    if (!trigger) return;
    e.stopPropagation();
    var open = trigger.getAttribute('aria-expanded') === 'true';
    closeMenus();
    if (open) return;
    trigger.setAttribute('aria-expanded', 'true');
    menuHeld = onBack(function () { closeMenus(true); });
    var menu = trigger.parentNode.querySelector('.player-menu');
    show(menu);
    keepInside(menu);
    if (menu === els.chapterMenu) openChapters();
    focusMenu(menu);
    var list = menu.querySelector('.player-menu-list');
    if (list) MM.tracks.fadeEnds(list);
    showControls();
  });
  document.addEventListener('click', function (e) {
    if (!e.target.closest || !e.target.closest('.player-menu-wrap')) closeMenus();
  });

  /* A window that narrows, or a phone that turns, moves the open menu's edge: it is kept inside. */
  function keepOpenInside() {
    var opened = openTrigger();
    if (opened) keepInside(opened.parentNode.querySelector('.player-menu'));
    var boxes = chooser && chooser.isOpen() ? root.querySelectorAll('.player-av') : [];
    if (!boxes.length) return;
    var box = boxes[boxes.length - 1];
    if (box.getClientRects().length) { keepInside(box); return; }
    /* A phone turned to where its control is shown in the other bar: the sheet, in the bar that
       is out of sight now, closes, and the focus goes to the control that is seen. */
    var lostFocus = box.contains(document.activeElement) || document.activeElement === document.body;
    chooser.close(false);
    var seen = Array.prototype.filter.call(root.querySelectorAll('[data-av-btn]'), function (b) { return b.getClientRects().length > 0; })[0];
    if (seen && lostFocus) seen.focus();
  }
  window.addEventListener('resize', keepOpenInside);
  window.addEventListener('orientationchange', keepOpenInside);

  /* ---- toasts clear of what is open ------------------------------------ */

  /* Each layout leaves room for a toast beside an open menu, the chooser and the shortcuts; a toast
     whose words run to more lines than that room holds takes from the open box as much height as
     it needs, measured, and the box scrolls. With too little left even so, the toasts wait for it
     to close. A box gives back what it gave only once closed, so that it does not jump as toasts go. */
  var TOAST_GAP_PX = 8;
  var BOX_LEAST_PX = 120;
  var BOX_WATCH = '.player-menu, .player-av, [data-keys]';
  var TOAST_WATCH = '#ui-toast-host, .ui-toast, ' + BOX_WATCH;
  var clearPending = false;
  /* A box or a toast sliding in is measured where it is on its way, so again where it comes to
     rest: when its slide ends, and after the longest slide, where none ran or its end was unheard. */
  var SETTLED_MS = 400;
  var toastsAndBoxes = [];

  function openBoxes() {
    return Array.prototype.filter.call(root.querySelectorAll(BOX_WATCH), function (b) {
      return !b.hidden && !b.classList.contains('is-leaving') && b.getClientRects().length > 0;
    });
  }

  function clearOfToasts(anew) {
    clearPending = false;
    var boxes = openBoxes();
    root.querySelectorAll('[data-toast-room]').forEach(function (b) {
      if (!anew && boxes.indexOf(b) >= 0) return;
      b.style.maxHeight = '';
      b.removeAttribute('data-toast-room');
    });
    var host = document.getElementById('ui-toast-host');
    if (!host) return;
    /* A held toast keeps its place, so it is measured as if shown. */
    var toasts = Array.prototype.filter.call(host.children, function (t) {
      return !t.classList.contains('is-leaving') && t.getClientRects().length > 0;
    });
    var seen = boxes.concat(toasts);
    if (seen.some(function (n) { return toastsAndBoxes.indexOf(n) < 0; })) setTimeout(clearSoon, SETTLED_MS);
    toastsAndBoxes = seen;
    var toastBoxes = toasts.map(function (t) { return t.getBoundingClientRect(); });
    /* Hidden, a toast's time stops: it is seen whole once the box closes. */
    window.UIFeedback.hold(toastBoxes.length > 0 && roomForToasts(boxes, toastBoxes));
  }

  /* Each box shrinks clear of the toasts where it can; whether one is still under them. */
  function roomForToasts(boxes, toastBoxes) {
    var top = Math.min.apply(null, toastBoxes.map(function (r) { return r.top; }));
    var bottom = Math.max.apply(null, toastBoxes.map(function (r) { return r.bottom; })) + TOAST_GAP_PX;
    var left = Math.min.apply(null, toastBoxes.map(function (r) { return r.left; }));
    var right = Math.max.apply(null, toastBoxes.map(function (r) { return r.right; }));
    var over = function (r) {
      return r.left < right && r.right > left && r.top < bottom && r.bottom > top ? bottom - r.top : 0;
    };
    return boxes.filter(function (b) {
      /* A box held in the middle shrinks from both ends: a few steps take it clear. */
      for (var step = 0; step < 6; step++) {
        var r = b.getBoundingClientRect();
        var by = over(r);
        if (!by) return false;
        if (r.height - by < BOX_LEAST_PX) break;
        b.style.maxHeight = (r.height - by) + 'px';
        b.setAttribute('data-toast-room', '');
      }
      return over(b.getBoundingClientRect()) > 0;
    }).length > 0;
  }

  function clearSoon() {
    if (clearPending) return;
    clearPending = true;
    window.requestAnimationFrame(function () { clearOfToasts(false); });
  }

  function settled(e) {
    if (e.target.matches && e.target.matches(BOX_WATCH)) clearSoon();
  }
  root.addEventListener('animationend', settled);
  root.addEventListener('transitionend', settled);

  /* The page says what stands over the controls, as a class on html, for the toasts' places. */
  function markOpenBoxes() {
    var html = document.documentElement;
    html.classList.toggle('player-menu-open', !!root.querySelector('.player-menu--up:not([hidden]), [data-keys]:not([hidden])'));
    html.classList.toggle('player-av-open', !!root.querySelector('.player-av:not(.is-leaving)'));
  }

  if (window.MutationObserver) {
    new window.MutationObserver(function (seen) {
      markOpenBoxes();
      if (seen.some(function (m) {
        return m.target.closest(TOAST_WATCH) || Array.prototype.some.call(m.addedNodes, function (n) {
          return n.nodeType === 1 && n.matches(TOAST_WATCH);
        });
      })) clearSoon();
    }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['hidden', 'class'] });
  }
  window.addEventListener('resize', function () { clearOfToasts(true); });

  /* ---- full screen ---------------------------------------------------- */

  function fullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }

  function toggleFullscreen() {
    if (fullscreenElement()) {
      (document.exitFullscreen || document.webkitExitFullscreen).call(document);
      return;
    }
    var enter = root.requestFullscreen || root.webkitRequestFullscreen;
    if (enter) {
      var p = enter.call(root);
      if (p && p.catch) p.catch(function () {});
    } else if (video.webkitEnterFullscreen) {
      /* iPhone: only the video element itself can go full screen. */
      video.webkitEnterFullscreen();
    }
  }

  function showFullscreen() {
    var on = !!fullscreenElement();
    setName(els.fullscreen, on ? 'Exit full screen' : 'Full screen', 'F');
    MM.dom.setIcon(els.fullscreen.querySelector('.ico'), on ? 'i-compress' : 'i-expand');
  }

  els.fullscreen.addEventListener('click', toggleFullscreen);
  video.addEventListener('dblclick', function () {
    if (lastPointer === 'mouse' && !startedElsewhere) toggleFullscreen();
  });
  ['fullscreenchange', 'webkitfullscreenchange'].forEach(function (name) {
    document.addEventListener(name, function () {
      showFullscreen();
      /* Escape leaves full screen without a word to the page: it says the same there. */
      if (!fullscreenElement() && countdownTimer !== null) hideUpnext();
    });
  });

  /* ---- picture in picture -------------------------------------------- */

  function pipWorks() {
    if (document.pictureInPictureEnabled && local.requestPictureInPicture) return true;
    return typeof local.webkitSupportsPresentationMode === 'function' &&
      local.webkitSupportsPresentationMode('picture-in-picture');
  }

  function inPip() {
    return document.pictureInPictureElement === local || local.webkitPresentationMode === 'picture-in-picture';
  }

  function togglePip() {
    var p = null;
    if (document.pictureInPictureElement === local) p = document.exitPictureInPicture();
    else if (inPip()) local.webkitSetPresentationMode('inline');
    else if (document.pictureInPictureEnabled && local.requestPictureInPicture) p = local.requestPictureInPicture();
    else local.webkitSetPresentationMode('picture-in-picture');
    if (p && p.catch) p.catch(function () {});
  }

  function showPip() {
    var on = inPip();
    setName(els.pip, on ? 'Exit picture in picture' : 'Picture in picture', 'P');
    MM.dom.setIcon(els.pip.querySelector('.ico'), on ? 'i-pip-exit' : 'i-pip');
  }

  var hasPip = pipWorks();
  els.pip.hidden = !hasPip;
  q('[data-keys-pip]').hidden = !hasPip;
  els.pip.addEventListener('click', togglePip);
  ['enterpictureinpicture', 'leavepictureinpicture', 'webkitpresentationmodechanged'].forEach(function (name) {
    local.addEventListener(name, showPip);
  });

  /* ---- controls hiding ------------------------------------------------ */

  var idleTimer = null;

  function showControls() {
    root.classList.remove('is-idle');
    placeCues();
    scheduleIdle();
    if (ignoredTimer !== null) waitForRating();
  }

  /* Whether the mouse or a finger, not the keyboard, last moved the focus.
     :focus-visible cannot say: any key pressed after a click sets it. */
  var focusByPointer = false;

  /* Keyboard focus on a control keeps the controls up; mouse focus does not. */
  function keyboardInChrome() {
    return !focusByPointer && root.contains(document.activeElement);
  }

  function scheduleIdle() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(function () {
      if (!video.paused && !dragging && !menuOpen() && !(playOn && playOn.isOpen()) && !shown(els.message) && !keyboardInChrome()) goIdle();
    }, IDLE_MS);
  }

  /* A preview goes with the controls, also from under a mouse that rests on the bar. */
  function goIdle() {
    /* While a TV plays it, this page is what steers it. */
    if (isAway() || airplayed()) return;
    clearTimeout(idleTimer);
    root.classList.add('is-idle');
    placeCues();
    hideBubble();
  }

  var lastPointer = 'mouse';
  root.addEventListener('pointerdown', function (e) {
    lastPointer = e.pointerType || 'mouse';
    focusByPointer = true;
  });
  root.addEventListener('pointermove', function (e) {
    if (e.pointerType === 'mouse') showControls();
  });
  /* Keyboard focus must never land on controls that cannot be seen. */
  root.addEventListener('focusin', function (e) {
    if (e.target !== els.upnextCancel) cancelFocusedByCard = false;
    showControls();
  });

  /* A click on the picture plays or pauses; a tap shows or hides the controls.
     With a menu open either only closes it; at the end of the video neither
     starts it over, and neither tries again after an error: only Play and
     Space do. The second click of a double one only undoes the first, and does
     nothing where the first was on a button that has gone since. */
  var clickToggled = false;
  var startedElsewhere = false;
  document.addEventListener('mousedown', function (e) {
    if (!(e.detail > 1)) startedElsewhere = e.target !== video;
  }, true);
  video.addEventListener('click', function (e) {
    var undoes = clickToggled;
    clickToggled = false;
    if (menuOpen()) {
      closeMenus();
      showControls();
    } else if (video.ended) {
      hideUpnext();
      showControls();
    } else if (lastPointer === 'mouse') {
      if (!shown(els.message) && !startedElsewhere && (undoes || !(e.detail > 1))) {
        togglePlay(false);
        clickToggled = true;
      }
      showControls();
    } else if (root.classList.contains('is-idle')) {
      showControls();
    } else if (!video.paused) {
      goIdle();
    }
  });

  /* ---- keyboard ------------------------------------------------------- */

  var heldOn;                // where the key now held down went down
  var keysUsed = false;      // a phone has no keys to be told of, unless one was pressed
  var finePointer = window.matchMedia('(pointer: fine)');
  document.addEventListener('keydown', function (e) {
    keysUsed = true;
    // A question of the page's, open or on its way out, has the keys: its Escape is its own.
    if (document.querySelector('.ui-confirm-overlay')) return;
    if (!e.repeat) {
      heldOn = e.target;
    } else if (e.key === 'Enter' && (e.target !== heldOn || e.target === els.play)) {
      e.preventDefault();
      return;
    }
    if (playOn && playOn.isOpen()) return;
    var asks = [els.ask, els.leaveCard].filter(function (card) { return card && card.open; })[0];
    if (asks) {
      /* Safari's own step passes over buttons and links. */
      if (e.key === 'Tab') {
        e.preventDefault();
        var stops = asks.querySelectorAll('.player-pill');
        (document.activeElement === stops[0] ? stops[1] : stops[0]).focus();
      }
      return;
    }
    if (chooser && chooser.key(e)) {
      focusByPointer = false;
      showControls();
      return;
    }
    showControls();
    /* Option and Tab is how Safari reaches the buttons. */
    if (e.key === 'Tab') focusByPointer = cancelFocusedByCard = false;
    if (e.ctrlKey || e.metaKey || e.altKey || onTv() || opening() || lostShown) return;
    var tag = e.target && e.target.tagName;
    var onControl = tag === 'BUTTON' || tag === 'A' || tag === 'INPUT';
    if (menuOpen()) focusByPointer = false;
    if (e.key === 'Escape') {
      if (menuOpen()) closeMenus(true);
      else if (shown(els.keys)) hideKeys();
      else if (skipCount) keepSkip();
      else if (shown(els.rate) && (!upnextOpen() || els.rate.contains(document.activeElement))) endRating();
      else if (upnextOpen()) hideUpnext();
      /* Full screen ends by the browser's own Escape; outside it, Escape is the Back arrow. */
      else if (!fullscreenElement()) stepBack(false);
      return;
    }
    if (menuOpen()) {
      if (e.key === 'Tab') { closeMenus(true); return; }
      if (e.key === 'ArrowUp' || e.key === 'ArrowDown' || e.key === 'Home' || e.key === 'End') {
        e.preventDefault();
        moveInMenu(e.key);
        return;
      }
    }
    if (e.key === ' ' || e.key === 'Spacebar') {
      if (onControl && !(cancelFocusedByCard && e.target === els.upnextCancel && playKeyIsButton())) {
        /* Space presses a control the keyboard is on, not one the mouse left the focus on. */
        if (!focusByPointer || !e.target.closest('.player-chrome, .player-rate')) return;
        e.target.blur();
      }
      e.preventDefault();
      if (!e.repeat) playKey();
    } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      if (els.rate.contains(e.target)) {
        e.preventDefault();
        moveInRating(e.key === 'ArrowLeft' ? -1 : 1);
        return;
      }
      /* The slider's own where the keyboard is on it, not where the mouse left the focus. */
      if ((tag === 'INPUT' && !focusByPointer) || menuOpen()) return;
      e.preventDefault();
      skip(e.key === 'ArrowLeft' ? -SKIP_S : SKIP_S);
      if (e.target === els.seek) peekBubble();
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      /* The seek bar's and the slider's own, where the keyboard is on them. */
      if (e.target === els.seek || (tag === 'INPUT' && !focusByPointer) || noVolume()) return;
      e.preventDefault();
      stepVolume(e.key === 'ArrowUp' ? VOLUME_STEP : -VOLUME_STEP);
    } else if (e.key === 'k' || e.key === 'K') {
      e.preventDefault();
      if (!e.repeat) playKey();
    } else if ((e.key === 'c' || e.key === 'C') && !e.repeat) {
      if (chooser && chooser.isOpen()) {
        e.preventDefault();
        chooser.close(true);
        return;
      }
      var tracksBtn = chooser && [els.tracks, els.tracksTop].map(function (wrap) {
        return wrap && wrap.querySelector('[data-av-btn]');
      }).filter(function (b) { return b && b.getClientRects().length; })[0];
      if (!tracksBtn) return;
      e.preventDefault();
      // As a press from the keys: the chooser takes the focus to the track that plays.
      tracksBtn.click();
    } else if (e.key === 'm' || e.key === 'M') {
      if (noVolume()) return;
      e.preventDefault();
      toggleMute();
    } else if ((e.key === 'f' || e.key === 'F') && !isAway()) {
      e.preventDefault();
      toggleFullscreen();
    } else if ((e.key === 'p' || e.key === 'P') && hasPip && !isAway()) {
      e.preventDefault();
      togglePip();
    } else if (e.key === '?') {
      e.preventDefault();
      if (shown(els.keys)) hideKeys();
      else showKeys();
    } else if (e.key === 's' || e.key === 'S') {
      /* The next episode's card stands where the skip button was: S goes on now. */
      var goesOn = upnextOpen();
      if ((!skipMarker && !goesOn) || menuOpen()) return;
      e.preventDefault();
      if (goesOn) goOnFromHere(false);
      else skipNow();
    } else {
      return;
    }
    showControls();
  });

  /* ---- the list of keys ------------------------------------------------ */

  var keysFrom = null;       // what had the focus as the list opened

  function showKeys() {
    keysFrom = document.activeElement;
    show(els.keys);
    if (!keysHeld) keysHeld = onBack(hideKeys);
    q('[data-keys-close]').focus();
  }

  function hideKeys() {
    var hadFocus = els.keys.contains(document.activeElement);
    if (keysHeld) keysHeld();
    keysHeld = null;
    leave(els.keys);
    if (hadFocus) (keysFrom && keysFrom !== document.body && root.contains(keysFrom) ? keysFrom : els.play).focus();
  }

  q('[data-keys-close]').addEventListener('click', hideKeys);

  /* ---- next episode --------------------------------------------------- */

  /* What the video's end leads to. */
  function atEnd() {
    if (nextUnknown) findNext();
    /* Where an episode is missing and none is here after it, the card says so and stays. */
    else if (!next) askRating(els.upnext ? function () { showUpnext(true); } : leaveAtEnd);
    else {
      if (countdownTimer !== null) {
        /* The count that began in the credits goes on. */
        els.upnextCancel.textContent = 'Cancel';
        paintAway();
      } else if (autoplay && !next.missing) {
        goOrAsk(showUpnext);
      } else {
        showUpnext();
      }
      /* What cannot be seen is not asked. */
      if (upnextOpen() && !cannotBeSeen()) {
        if (roomForRating()) askRating(null);
        else rateAfterUpnext = true;
      }
    }
  }

  function leaveAtEnd() {
    /* The TV may be given something else from here. */
    if (away) return;
    if (showHref) window.location.href = showHref;
    else goBack();
  }

  /* The document at `href`: not a player's where the video cannot be played, and
     an empty one where the address leads elsewhere. */
  function fetchPage(href) {
    var abort = new AbortController();
    var timer = setTimeout(function () { abort.abort(); }, PAGE_WAIT_MS);
    return fetch(href, { credentials: 'same-origin', signal: abort.signal })
      .then(function (resp) {
        if (!resp.redirected && !resp.ok) throw Object.assign(new Error('HTTP ' + resp.status), { status: resp.status });
        return resp.redirected ? '' : resp.text();
      })
      .catch(function (err) {
        clearTimeout(timer);
        err.lost = !err.status || fromProxy(err.status);
        if (err.lost) MM.reach.failed();
        throw err;
      })
      .then(function (html) {
        clearTimeout(timer);
        var page = new DOMParser().parseFromString(html, 'text/html');
        /* Plex may answer again: the page that says it does not is no reason to leave this one. */
        if (page.querySelector('[data-plex-unavailable]')) throw new Error('Plex unavailable');
        return page;
      });
  }

  /* Ask Plex again what follows, through this video's own page. */
  var nextAsked = 0;
  function findNext() {
    var mine = ++nextAsked;
    var gen = generation;
    hideMessage();
    setLoading(true);
    fetchPage(withNext(window.location.href, 'only'))
      .then(function (page) {
        if (gen !== generation || mine !== nextAsked) return;
        reached();
        takeNext(page.getElementById('player'));
      })
      .catch(function (err) {
        return err.lost; // Otherwise still unknown.
      })
      .then(function (unreached) {
        if (gen !== generation || mine !== nextAsked) return;
        if (unreached && video.ended) {
          waitOut(function () {
            if (video.ended) findNext();
            else endLost();
          });
          return;
        }
        endLost();
        setLoading(false);
        if (!video.ended) return;
        if (nextUnknown) {
          leaveNative();
          showMessage(MSG_NEXT_UNKNOWN, findNext);
        } else {
          atEnd();
        }
      });
  }

  /* What follows, asked for apart from the page that left it pending. A dropped request is asked
     again after a short wait; unanswered for good, it stays unknown, and the end asks again. */
  var NEXT_RETRY_MS = [2000, 8000];
  var nextRetry;
  var nextAsking = null;     // the title whose next is being asked for
  var nextAgain = false;     // asked for once more meanwhile: a drop of that request asks again at once

  function askNext(tried) {
    var key = item.rating_key;
    if (!nextPending) return;
    if (nextAsking === key) { nextAgain = true; return; }
    clearTimeout(nextRetry);
    var mine = ++nextAsked;
    nextAsking = key;
    nextAgain = false;
    var done = function () {
      var again = nextAsking === key && nextAgain;
      if (nextAsking === key) nextAsking = null;
      nextAgain = false;
      return again;
    };
    fetchPage(withNext(window.location.href, 'only'))
      .then(function (page) {
        done();
        if (mine !== nextAsked || item.rating_key !== key) return;
        takeNext(page.getElementById('player'));
      })
      .catch(function () {
        var again = done();
        if (mine !== nextAsked || item.rating_key !== key) return;
        var n = tried || 0;
        if (again) { askNext(n); return; }
        if (n >= NEXT_RETRY_MS.length) return;
        nextRetry = setTimeout(function () {
          if (mine === nextAsked && item.rating_key === key) askNext(n + 1);
        }, NEXT_RETRY_MS[n]);
      });
  }

  function takeNext(el) {
    readNext(el);
    fillSlot(el, 'next');
    fillSlot(el, 'upnext');
    setupNext();
    onMediaAction('nexttrack', next ? function () { goNext(false); } : null);
  }

  /* An episode missing as this one began may have landed since, or could not be told then. */
  var lookedAgain = null;    // the title it was asked of
  function lookAgain() {
    var key = item.rating_key, d = duration();
    if (!showHref || lookedAgain === key || nextUnknown || (next && !next.missing && !nextUnsure) || !d || position() < d - LOOK_AGAIN_S) return;
    lookedAgain = key;
    fetchPage(withNext(window.location.href, 'only'))
      .then(function (page) {
        var el = page.getElementById('player');
        if (item.rating_key !== key || switching || upnextOpen() || !el || el.getAttribute('data-next-state') === 'unknown') return;
        /* A gap already said stands where this look cannot tell. */
        if (el.hasAttribute('data-unsure') && (nextMissing || (next && next.missing))) return;
        takeNext(el);
        if (away && away.play) keepWith();
      })
      .catch(function () { /* What was known stands. */ });
  }

  function fillSlot(el, name) {
    var slot = q('[data-slot="' + name + '"]');
    var from = el.querySelector('[data-slot="' + name + '"]');
    var hadFocus = slot.contains(document.activeElement);
    /* The same title put in again would be said again. */
    if (name === 'titles' && from && from.textContent === slot.textContent) return;
    slot.textContent = '';
    while (from && from.firstChild) slot.appendChild(from.firstChild);
    if (hadFocus) (slot.querySelector('a') || els.play).focus();
    swellPills(slot);
  }

  /* Each pill of the controls swells round the pointer, as the remote's do (core/swell.js). Their
     glass fades with the controls (_player.css), and nothing of it keeps them up. */
  function swellPills(scope) {
    if (!MM.swell) return;
    scope.querySelectorAll('.player-chrome .player-pill').forEach(function (pill) {
      MM.swell.attach(pill, { skin: '::before' });
    });
  }

  /* Play the next episode here, or open its page when that cannot be done.
     `savedAt` is the place to save this one at, where that is not where it stands. */
  function goNext(byItself, savedAt) {
    if (!byItself) pressedPlay();
    if (!next || switching || onTv() || opening() || lostShown) return;
    if (byItself) sitting.count++;
    openNext(byItself, savedAt);
  }

  function openNext(byItself, savedAt) {
    var href = next.href;
    dropHold();
    switching = true;
    swapping = true;
    wantPlaying = true;
    clickToggled = false;
    hideUpnext();
    dropRating();
    hideMessage();
    holdFrame(true);
    showSubtitle(next.label);
    var stopped = release(savedAt);
    var gen = generation;
    setLoading(true);
    showSkip();
    showControls();
    askPage();

    function askPage() {
      Promise.all([fetchPage(withNext(href, 'later')), stopped])
        .then(function (done) {
          if (gen !== generation) return;
          reached();
          takePage(done[0], href);
          switching = false;
          startStream(startS);
        }, function (err) {
          if (gen !== generation) return;
          if (err.lost) waitOut(askPage, stay);
          else nextUnreached(err);
        })
        .catch(function () {
          if (gen !== generation) return;
          saveSitting(byItself);
          window.location.href = href;
          /* The browser may stay here after all: stopped, or with nothing to show. */
          setTimeout(nextUnreached, PAGE_WAIT_MS);
        });
    }

    function nextUnreached(err) {
      if (gen !== generation) return;
      endLost();
      stay();
      leaveNative();
      showMessage(MSG_NEXT_UNREACHED, err && err.status === 404 ? null : again);
    }

    function again() { goNext(false); }

    function stay() {
      switching = false;
      showSubtitle(item.subtitle);
      saveSitting(false);
      if (lost) lost.again = function () { openNext(byItself); };
    }
  }

  function showSubtitle(text) {
    q('.player-subtitle').textContent = text;
  }

  /* Become the page of another video. */
  function takePage(page, href) {
    var el = page.getElementById('player');
    if (!el) throw new Error('not a player page');
    var want = wantPlaying;
    var stepped = wants() === 'auto' && override;
    closeMenus(true);
    endDrag({ pointerType: 'touch' }, false);
    hideBubble();
    readPage(el);
    if (away) {
      here.rows = rows;
      rows = awayRows();
      /* Tracks are the title's own; that there are to be none is not. */
      if (subtitle !== 'off') subtitle = null;
      audio = null;
    }
    dropSwitch();
    resetVideo(startS);
    wantPlaying = want;
    if (stepped) {
      /* The connection is the same: Automatic goes on from where it had got to. */
      override = rowFor(stepped).id;
      good = choice();
      autoTop = rowFor('auto').id;
    }
    ['titles', 'next', 'upnext'].forEach(function (name) { fillSlot(el, name); });
    setupNext();
    root.querySelectorAll('[data-back]').forEach(function (a) { a.setAttribute('href', backHref); });
    els.seek.setAttribute('aria-valuemax', String(Math.round(item.duration_s || 0)));
    document.title = page.title;
    window.history.replaceState(window.history.state, '', href);
    showMedia();
    buildQualityMenu();
    drawMarks();
    render();
    askNext();
  }

  /* What the system's own media controls call the video, and what their buttons do here. */
  function showMedia() {
    var media = navigator.mediaSession;
    if (!media) return;
    if (window.MediaMetadata) {
      var meta = showHref ? { title: item.subtitle, artist: item.title } : { title: item.title };
      meta.artwork = [{ src: posterSrc() }];
      media.metadata = new MediaMetadata(meta);
    }
    onMediaAction('nexttrack', next ? function () { goNext(false); } : null);
    showMediaPlace();
  }

  /* An episode shows its show's poster. */
  function posterSrc() {
    var key = item.show_key || item.rating_key;
    return '/api/poster/' + encodeURIComponent(key);
  }

  function onMediaAction(name, fn) {
    var media = navigator.mediaSession;
    if (!media || typeof media.setActionHandler !== 'function') return;
    try { media.setActionHandler(name, fn); } catch (e) { /* an action this browser does not know */ }
  }

  function playingNow() { return swapping ? wantPlaying : !(video.paused || video.ended); }

  onMediaAction('play', function () { if (!playingNow()) togglePlay(true); });
  onMediaAction('pause', function () {
    /* The system's Pause, as when another app takes the sound, is no answer to a card. */
    if (shown(els.message)) {
      wantPlaying = false;
      video.pause();
    } else if (countdownTimer !== null && video.ended) {
      holdCount();
    } else if (playingNow()) {
      togglePlay(true);
    }
  });
  onMediaAction('seekbackward', function (d) { skip(-((d && d.seekOffset) || SKIP_S)); });
  onMediaAction('seekforward', function (d) { skip((d && d.seekOffset) || SKIP_S); });
  onMediaAction('seekto', function (d) {
    if (!d || !isFinite(d.seekTime)) return;
    /* A scrub sends a place at every step: only where it stops is the video sent. */
    if (d.fastSeek) aimAt(d.seekTime);
    else seekTo(d.seekTime);
  });

  /* Where the lock screen's bar stands; it runs on by itself at the rate it is told. */
  function showMediaPlace() {
    var media = navigator.mediaSession;
    if (!media || typeof media.setPositionState !== 'function') return;
    var d = duration();
    if (!(d > 0) || !isFinite(d)) return;
    try {
      media.setPositionState({ duration: d, playbackRate: video.playbackRate || 1, position: Math.min(d, Math.max(0, position())) });
    } catch (e) { /* a state this browser refuses */ }
  }
  ['durationchange', 'ratechange', 'seeked', 'loadedmetadata', 'playing'].forEach(function (name) {
    onVideo(name, showMediaPlace);
  });

  function upnextOpen() {
    return !!els.upnext && shown(els.upnext);
  }

  function hideUpnext() {
    stopCountdown();
    upnextHeld = false;
    els.upnextStatus.textContent = '';
    var card = els.upnext;
    if (!upnextOpen()) return;
    card.classList.remove('is-counting');
    var hadFocus = card.contains(document.activeElement);
    leave(card);
    paintAway();
    if (hadFocus) focusControls();
    /* What hides it may go on to the next episode at once. */
    if (rateAfterUpnext) setTimeout(function () {
      if (rateAfterUpnext && video.ended && !upnextOpen()) askRating(null);
    }, 0);
  }

  function stopCountdown() {
    if (countdownTimer === null) return;
    clearInterval(countdownTimer);
    countdownTimer = null;
    tellCount(null);
    showPlayState();
  }

  /* A way that carries on goes on with the count where the page is left. */
  function tellCount(until) { if (away && away.play && away.play.counts) away.play.counts(until); }

  /* The card, counting down where the next episode begins by itself: not where it is to `wait`. */
  function showUpnext(wait) {
    var counts = autoplay && !wait && !!next && !next.missing;
    stopCountdown();
    upnextHeld = false;
    /* With nothing to follow, the card says only which episode is not here. */
    if (next) {
      els.upnextIn.hidden = !counts;
      els.upnextFill.style.animationDuration = COUNTDOWN_S + 's';
      els.upnextCancel.textContent = creditsPlayOn() ? 'Watch credits' : 'Cancel';
    }
    els.upnext.classList.toggle('is-counting', counts);
    show(els.upnext);
    showSkip();
    els.upnextStatus.textContent = counts
      ? 'Next episode in ' + COUNTDOWN_S + ' seconds: ' + next.label + '. ' +
        (keysUsed || finePointer.matches ? 'Enter or Escape cancels; S plays it now.' : creditsPlayOn() ? 'Tap Watch credits to keep watching.' : 'Tap Cancel to stay.')
      : !next ? els.upnext.querySelector('.player-card-title').textContent
        : (next.missing ? next.missing + ' ' : '') + 'Next episode: ' + next.label;
    paintAway();
    showControls();
    if (!counts) return;
    // Whoever wants the next episode need only wait: a press is for staying.
    if (!(els.rate && els.rate.contains(document.activeElement))) {
      els.upnextCancel.focus({ preventScroll: true });
      cancelFocusedByCard = document.activeElement === els.upnextCancel;
    }
    var until = Date.now() + COUNTDOWN_S * 1000;
    var count = function () {
      var left = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      els.countdown.textContent = String(left);
      if (left > 0) return;
      hideUpnext();
      goOrAsk(function () { goOnFromHere(true); });
    };
    countdownTimer = setInterval(count, 250);
    tellCount(until);
    count();
  }

  /* The last credits, where the next episode is to begin by itself at them: no scene follows. */
  function creditsLeadOn() {
    var m = lastCredits();
    return autoplay && !!next && !next.missing && !!m && duration() - m.end_s <= SCENE_S ? m : null;
  }

  function inLastCredits(t) {
    var m = creditsLeadOn();
    return !!m && t >= m.start_s;
  }

  /* The card came over the credits, which play on under it. */
  function creditsPlayOn() { return creditsOffered && !video.ended; }
  function overCreditsCard() { return creditsPlayOn() && upnextOpen(); }

  /* Played into the last credits: the card counts down to the next episode over them, once in
     each pass through them. */
  function offerNextAtCredits() {
    if (!inLastCredits(position())) {
      creditsOffered = false;
      creditsRun = { s: 0, due: false };
      return;
    }
    /* In the system's own full screen player it could not be seen: the end has the card. */
    if (creditsOffered || !creditsRun.due || !els.upnext || upnextOpen() || video.paused || video.ended || switching ||
      swapping || dragging || pendingStart !== null || shown(els.message) || onTv() || opening() ||
      (els.ask && els.ask.open) || inNative()) return;
    var unasked = !question.put && !question.over && !question.tried && !cannotBeSeen();
    if (!roomForBoth() && (unasked || question.asking || rating)) {
      /* No room for the two: the question comes first, and the card once it has gone. */
      if (unasked) {
        question.due = true;
        askInCredits();
      }
      return;
    }
    creditsOffered = true;
    showUpnext();
    /* As at the end: the question beside the card. */
    if (unasked) {
      question.due = true;
      askInCredits();
    }
  }

  /* Played into the last credits, the card comes once their first names have been seen; reached
     by a jump, after they have played a while, as the question does. */
  function playedInCredits(from, to) {
    if (!inLastCredits(to)) return;
    if (!inLastCredits(from)) creditsRun.playedInto = true;
    creditsRun.s += to - Math.max(from, creditsLeadOn().start_s);
    if (creditsRun.s >= (creditsRun.playedInto ? CREDITS_LAND_S : CREDITS_PLAYED_S)) creditsRun.due = true;
  }

  function toggleAutoplay() {
    autoplay = !autoplay;
    saveSetting(AUTOPLAY_KEY, autoplay);
    q('[data-autoplay]').setAttribute('aria-checked', String(autoplay));
    if (upnextOpen() && !upnextHeld) {
      showUpnext();
      showPlayState();
    }
  }

  /* The picture of the next episode, or of its show; without either the card has none. */
  function setupStill() {
    var img = els.still = els.upnext.querySelector('[data-still]');
    var there = function () { img.hidden = false; };
    var none = function () {
      var instead = img.getAttribute('data-fallback');
      img.removeAttribute('data-fallback');
      if (instead) img.setAttribute('src', instead);
      else img.hidden = true;
    };
    img.addEventListener('load', there);
    img.addEventListener('error', none);
    /* It may have come, or failed, before this script. */
    if (img.complete) (img.naturalWidth ? there : none)();
  }

  /* The controls of the next episode, in the page's own slots. */
  function setupNext() {
    els.upnext = q('[data-upnext]');
    if (!els.upnext) return;
    els.upnextIn = q('[data-upnext-in]');
    els.upnextFill = q('[data-upnext-fill]');
    els.countdown = q('[data-countdown]');
    els.upnextCancel = q('[data-upnext-cancel]');
    if (!next) {
      q('[data-upnext-cancel]').addEventListener('click', function () {
        hideUpnext();
        leaveAtEnd();
      });
      return;
    }
    setupStill();
    q('[data-next-btn]').addEventListener('click', function (e) {
      /* A new tab or window stays the browser's. */
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      goNext(false);
    });
    q('[data-upnext-play]').addEventListener('click', function () { goOnFromHere(false); });
    q('[data-upnext-cancel]').addEventListener('click', hideUpnext);
  }

  /* ---- are you still watching ------------------------------------------ */

  /* The episodes that began by themselves and the last sign of anybody since. */
  var sitting;

  /* Opening a page is a sign of somebody, unless this one opened by itself
     because the last could not go on to it in place. */
  function startSitting() {
    var held = null;
    try { held = JSON.parse(window.sessionStorage.getItem(SITTING_KEY)); } catch (e) { /* storage blocked */ }
    if (held && held.goes_on) {
      sitting = { count: held.count, lastActivity: held.lastActivity };
      if (held.pressed < pressedAt) pressedAt = held.pressed;
      saveSitting(false);
    } else {
      noteActivity();
    }
  }

  function saveSitting(goesOn) {
    var held = { count: sitting.count, lastActivity: sitting.lastActivity, goes_on: !!goesOn, pressed: pressedAt };
    try { window.sessionStorage.setItem(SITTING_KEY, JSON.stringify(held)); } catch (e) { /* storage blocked */ }
  }

  function noteActivity() {
    sitting = { count: 0, lastActivity: Date.now() };
    saveSitting(false);
  }

  ['pointerdown', 'keydown', 'click'].forEach(function (name) {
    document.addEventListener(name, function (e) { if (e.isTrusted) noteActivity(); }, true);
  });

  /* Go on, unless it is time to ask first. */
  function goOrAsk(go) {
    var due = sitting.count >= ASK_AFTER_EPISODES || Date.now() - sitting.lastActivity >= ASK_AFTER_MS;
    if (due) ask();
    else go();
  }

  function ask() {
    dropRating();
    leaveNative();
    swapping = true;
    holdFrame();
    release();
    setLoading(false);
    q('[data-ask-line]').textContent = 'Next: ' + next.label;
    var still = els.ask.querySelector('[data-still]');
    still.hidden = els.still.hidden;
    if (!still.hidden) still.setAttribute('src', els.still.getAttribute('src'));
    q('[data-ask-back]').setAttribute('href', showHref);
    els.ask.returnValue = '';
    els.ask.showModal();
    showSkip();
  }

  /* A question must not hide behind the system's own player. */
  function inNative() {
    return !!video.webkitPresentationMode && video.webkitPresentationMode !== 'inline';
  }

  function nativelyShown() { return inNative() || !!document.pictureInPictureElement; }

  function leaveNative() {
    if (inNative()) {
      video.webkitSetPresentationMode('inline');
    } else if (document.pictureInPictureElement) {
      document.exitPictureInPicture().catch(function () {});
    }
  }

  if (els.ask) {
    q('[data-ask-continue]').addEventListener('click', function () {
      els.ask.close('continue');
      goNext(false);
    });
    els.ask.addEventListener('cancel', function (e) {
      e.preventDefault();
      window.location.href = showHref;
    });
    /* The browser closes it at a second Escape, even where the details do not open. */
    els.ask.addEventListener('close', function () {
      if (els.ask.returnValue === 'continue') return;
      swapping = false;
      showUpnext(true);
      showPlayState();
    });
  }

  /* ---- a rating at the end --------------------------------------------- */

  var ratingAsked = 0;       // bumps with every question and whenever one no longer matters
  var ratingWait = null;     // runs until it is known whether to ask
  var rating = null;         // the set of thumbs of the card
  var ratingRef;             // the title it rates
  var tight = window.matchMedia('(max-width: 659.98px) and (max-height: 599.98px)'); // as in the CSS
  var rateAfterUpnext = false;
  var onReturn = null;       // what the end leads to, once the hidden page is seen again
  var rateHovered = false;   // the mouse is on the card
  var overCredits = false;   // the card came while the video played
  var goOnAfter = null;      // what the end leads to once the card is done with
  var ratedTimer = null;
  var ignoredTimer = null;
  var unsavedRating = null;  // {ref, level} on its way to the server

  /* Ask the server, once `saved` is taken and if it is `still` wanted then, whether to ask what the
     person thought: the question, or null. It gives each only once, so one that cannot be shown
     as it comes is held. */
  function askOnce(saved, still) {
    var mine = question;
    mine.tried = true;
    mine.asking = saved.then(function (taken) {
      if (mine !== question) return null;
      if (!still()) mine.tried = false;
      if (!taken || !mine.tried) return null;
      return MM.api.post('/api/watch/ratings/ask/' + encodeURIComponent(item.rating_key));
    }).then(function (data) {
      mine.held = data && data.ask ? data : null;
    }, function () {}).then(function () {
      mine.asking = null;
      return mine.held;
    });
    return mine.asking;
  }

  /* The last credits, where they are to be believed as the server sees it, or null. */
  function lastCredits() {
    var m = markers.filter(function (x) { return x.kind === 'credits' && x.final; }).pop();
    return m && m.start_s > duration() * CREDITS_FROM ? m : null;
  }

  /* Places are saved in tenths: one that rounds to before the credits is not in them yet. */
  function inCredits(t) {
    var m = lastCredits();
    return !!m && Math.round(t * 10) / 10 >= m.start_s && !afterCredits(t);
  }

  /* Whether a scene that comes after the credits is on at `t`. */
  function afterCredits(t) {
    var m = lastCredits();
    return !!m && duration() - m.end_s > SCENE_S && t >= m.end_s;
  }

  function pageHidden() { return document.visibilityState === 'hidden'; }

  function cannotBeSeen() { return nativelyShown() || pageHidden(); }

  /* The video has played from one place to another. */
  function playedOn(from, to) {
    if (!inCredits(to)) {
      question.creditsS = 0;
      question.due = false;
      if (rating && overCredits && afterCredits(to)) putOffRating();
      return;
    }
    if (rating && overCredits) leaveAlone(to - from);
    if (question.put || question.over) return;
    question.creditsS += to - from;
    if (!inCredits(from) || question.creditsS >= CREDITS_PLAYED_S) question.due = true;
    if (!question.due || cannotBeSeen() || !roomForRating()) return;
    if (question.held) showRating(question.held, null);
    else if (!question.tried) askInCredits();
  }

  function askInCredits() {
    var mine = question;
    var askedAt = ratingAsked;
    askOnce(saveProgress(), function () { return !switching && inCredits(position()); }).then(function (held) {
      if (!held || mine !== question || mine.put || askedAt !== ratingAsked) return;
      if (inCredits(position()) && !switching && !video.ended && !cannotBeSeen() && roomForRating()) showRating(held, null);
    });
  }

  /* At the end. `goOn`, or null where the next episode follows, comes after the question or
     in its place. */
  function askRating(goOn) {
    if (question.put) {
      endWithRating(goOn);
      return;
    }
    dropRating();
    if (goOn && pageHidden()) {
      onReturn = goOn;
      return;
    }
    var mine = ratingAsked;
    var since = Date.now();
    function heard(held) {
      if (mine !== ratingAsked) return;
      clearTimeout(ratingWait);
      if (held && pageHidden()) {
        onReturn = goOn;
        return;
      }
      if (held && !roomForRating()) {
        rateAfterUpnext = true;
        return;
      }
      if (held) {
        showRating(held, goOn);
        return;
      }
      ratingAsked++;
      if (goOn) goOn();
    }
    if (goOn) ratingWait = setTimeout(heard, RATE_WAIT_MS);
    /* A question that is answered too late to be put would be spent for nothing. */
    function askNow() {
      askOnce(endSaved, function () {
        return mine === ratingAsked && (!goOn || Date.now() - since <= RATE_WAIT_MS / 2);
      }).then(heard);
    }
    if (question.held) heard(question.held);
    else if (!question.asking) askNow();
    else question.asking.then(function (held) {
      if (mine !== ratingAsked) return;
      if (held) heard(held);
      else askNow();
    });
  }

  /* The question has been put before the end: open still, it is waited for. */
  function endWithRating(goOn) {
    if (!goOn) return;
    if (!rating) {
      goOn();
      return;
    }
    leaveNative();
    goOnAfter = goOn;
    waitForRating();
  }

  /* Where the card has no names by its thumbs it says the one given. */
  function showLevel(level) {
    var named = MM.ratings.LEVELS.filter(function (l) { return l.level === level; })[0];
    els.rateLevel.textContent = named ? named.name : '';
    els.rate.classList.toggle('is-rated', !!named);
  }

  /* Over the skip button where large text makes the two meet. */
  function keepOffSkip() {
    els.rate.classList.remove('player-rate--above');
    if (!shown(els.rate) || !shown(els.skip)) return;
    var card = els.rate.getBoundingClientRect();
    var skip = els.skip.getBoundingClientRect();
    els.rate.classList.toggle('player-rate--above', card.right > skip.left && card.bottom > skip.top);
  }
  window.addEventListener('resize', keepOffSkip);

  /* Whether the card can be seen: a small window has no room for it and the next episode's. */
  function roomForRating() { return !upnextOpen() || roomForBoth(); }
  function roomForBoth() { return !tight.matches && !(isAway() && window.innerWidth < 1200); }

  function showRating(held, goOn) {
    var text = 'How was ' + (held.season ? 'season ' + held.season + ' of ' : '') + held.title + '?';
    if (goOn) leaveNative();
    goOnAfter = goOn;
    question.put = true;
    question.aloneS = 0;
    rateHovered = false;
    overCredits = !video.ended;
    els.rateTitle.textContent = text;
    els.rateSet.textContent = '';
    ratingRef = held.ref;
    rating = MM.ratings.mount(held.ref, { variant: 'grid', again: overCredits });
    els.rateSet.appendChild(rating.node);
    /* A small window shows no names. */
    els.rateSet.querySelectorAll('button').forEach(function (b) { b.setAttribute('title', b.getAttribute('aria-label')); });
    els.rate.classList.toggle('player-rate--beside', !goOn);
    showLevel(null);
    show(els.rate);
    keepOffSkip();
    els.rateStatus.textContent = text;
    if (!overCredits) showControls();
    waitForRating();
  }

  /* The question goes, and nothing of it is to come. */
  function dropRating() {
    ratingAsked++;
    rateAfterUpnext = false;
    onReturn = null;
    [ratingWait, ratedTimer, ignoredTimer].forEach(clearTimeout);
    ignoredTimer = null;
    goOnAfter = null;
    if (!rating) return;
    rating.destroy();
    rating = null;
    els.rateStatus.textContent = '';
    if (els.rate.contains(document.activeElement)) focusControls();
    leave(els.rate);
  }

  /* The video is, or is to be, at `t` and not at its end: one put in the credits stays in them. */
  function leftEnd(t) {
    if (rating && overCredits && afterCredits(t)) {
      putOffRating();
      return;
    }
    if (!rating || !overCredits || !inCredits(t)) {
      dropRating();
      return;
    }
    goOnAfter = null;
    clearTimeout(ignoredTimer);
    ignoredTimer = null;
  }

  /* Out of the way of a scene: without an answer the question is put again at the end. */
  function putOffRating() {
    question.put = question.answered;
    dropRating();
  }

  /* The credits have played on for this long: one that nobody is at goes, for the end to put it. */
  function leaveAlone(playedFor) {
    if (pageHidden()) return;
    question.aloneS += playedFor;
    if (rateHovered || (!focusByPointer && els.rate.contains(document.activeElement))) question.aloneS = 0;
    if (question.aloneS < RATE_IGNORED_MS / 1000) return;
    question.over = true;
    putOffRating();
  }

  els.rate.addEventListener('pointerenter', function (e) { rateHovered = e.pointerType === 'mouse'; });
  els.rate.addEventListener('pointerleave', function () { rateHovered = false; });
  els.rate.addEventListener('pointerdown', function () { question.aloneS = 0; });

  function moveInRating(by) {
    var buttons = els.rateSet.querySelectorAll('button');
    var at = Array.prototype.indexOf.call(buttons, document.activeElement);
    buttons[at < 0 ? (by < 0 ? buttons.length - 1 : 0) : (at + by + buttons.length) % buttons.length].focus();
  }

  function endRating() {
    var goOn = goOnAfter;
    dropRating();
    if (goOn) goOn();
  }

  function waitForRating() {
    clearTimeout(ignoredTimer);
    ignoredTimer = null;
    if (!goOnAfter) return;
    ignoredTimer = setTimeout(function () {
      /* The keyboard in the card is somebody; a click leaves the focus behind. */
      if (!focusByPointer && !unsavedRating && els.rate.contains(document.activeElement)) waitForRating();
      else endRating();
    }, RATE_IGNORED_MS);
  }

  document.addEventListener('mm:rating', function (e) {
    var said = e.detail;
    if (said.phase === 'pending') unsavedRating = { ref: said.ref, level: said.level };
    else if (said.phase !== 'read') unsavedRating = null;
    if (rating && MM.ratings.canRate(ratingRef) === false) endRating();
    if (!rating || said.from !== rating.node) return;
    clearTimeout(ratedTimer);
    showLevel(said.level);
    question.answered = said.level !== null;
    if (said.phase === 'saved' && said.level !== null) ratedTimer = setTimeout(endRating, RATED_MS);
    else waitForRating();
  });

  q('[data-rate-close]').addEventListener('click', endRating);

  /* Leaving may cut off the request that a rating went out with. */
  function keepRating() {
    if (!unsavedRating) return;
    var none = unsavedRating.level === null;
    fetch('/api/watch/ratings/' + encodeURIComponent(unsavedRating.ref), {
      method: none ? 'DELETE' : 'PUT',
      credentials: 'same-origin',
      keepalive: true,
      headers: none ? {} : { 'Content-Type': 'application/json' },
      body: none ? undefined : JSON.stringify({ level: unsavedRating.level }),
    }).catch(function () {});
  }

  /* ---- back ------------------------------------------------------------ */

  var backTimer = null;      // runs while a step back is being made
  var backAt = 0;            // when it was asked for
  var stepping = false;      // the browser has begun to make it

  /* Whether a page that plays things led here, in this tab. */
  function ledHere() {
    if (window.history.length < 2 || !document.referrer) return false;
    var from = new URL(document.referrer);
    return from.origin === window.location.origin &&
      /^\/((watch\/)?(show|movie)\/[0-9]+|(show|movie)\/[a-z0-9-]+(\/season-[0-9]{1,4})?|(all|genre|person)\/[a-z0-9_-]+|search|library|downloads)?$/.test(from.pathname);
  }

  /* Kept with the entry, so a reload knows it too. */
  function noteOrigin() {
    var state = window.history.state || {};
    if (state.mmFrom === undefined && ledHere()) {
      state = Object.assign({}, state, { mmFrom: backHref });
      window.history.replaceState(state, '', window.location.href);
    }
    cameFrom = state.mmFrom;
  }

  /* Through the history the page comes back as it was left; a next episode may
     lead elsewhere than it did. A step the browser never makes is a link. */
  function goBack() {
    if (cameFrom !== backHref) { window.location.href = backHref; return; }
    // A second step would lead past the page that is on its way; one that is not is a link.
    if (backTimer !== null) {
      if (!stepping && Date.now() - backAt >= AGAIN_MS) window.location.href = backHref;
      return;
    }
    stepping = false;
    backAt = Date.now();
    window.history.back();
    backTimer = setTimeout(function () {
      backTimer = null;
      if (!stepping) window.location.href = backHref;
    }, PAGE_WAIT_MS);
  }

  root.addEventListener('click', function (e) {
    var link = e.target.closest('[data-back]');
    if (!link || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    stepBack(e);
  });

  /* What the Back arrow does: *e* is its click, or false where a key asks for the same. */
  function stepBack(e) {
    // What lies over the film gives up its entry first, or the step back would only take that.
    if (menuOpen() || keysHeld || sheetHeld) {
      if (e) e.preventDefault();
      leaveOver(function () { stepBack(false); });
      return;
    }
    dropRating();
    if (stopsOnLeaving()) {
      if (e) e.preventDefault();
      els.leaveCard.showModal();
      return;
    }
    if (cameFrom !== backHref) {
      if (!e) window.location.href = backHref;
      return;
    }
    if (e) e.preventDefault();
    goBack();
  }

  /* ---- playing elsewhere ----------------------------------------------- */

  function onTv() { return !!away && !!away.tv; }
  /* A TV has been chosen and has not begun. */
  function opening() { return !!attempt && attempt.opened; }
  function isAway() { return !!away || opening() || !!goneFrom; }
  function stopsOnLeaving() { return !!away && !!away.play && !away.play.carriesOn && !video.ended; }

  function coded(code) { return Object.assign(new Error(code), { code: code }); }
  function toast(text) { if (window.UIFeedback) window.UIFeedback.toast(text, { variant: 'info' }); }

  function awayName() {
    if (opening()) return attempt.name;
    if (!away) return goneFrom.name;
    if (onTv()) return away.tv.name;
    return away.play.name || away.way.label;
  }

  function pictureUrl() {
    var key = encodeURIComponent(item.rating_key);
    // Twice the 520px the away card draws it at.
    return showHref ? '/api/watch/thumb/' + key + '?w=1280' : '/api/poster/' + key + '?kind=art&w=1280';
  }

  function titleNow() {
    return {
      rating_key: item.rating_key, title: item.title, subtitle: item.subtitle,
      duration_s: item.duration_s, image: pictureUrl(),
    };
  }

  /* What goes on elsewhere keeps its quality; a new start on a TV plays what was last chosen
     on it, as this device's choice is this device's. */
  function tvQuality() {
    return away && away.play ? asked() : undefined;
  }

  function awayRows() { return onTv() ? TV_ROWS : TV_ROWS.slice(1); }

  /* What plays the title now is ended and its place saved, before something else is asked to play
     it. Settles with the place. */
  function stopHere() {
    var ended = video.ended;
    var at = ended ? 0 : position();
    var was = away;
    dropHold();
    dropGone();
    leaveNative();
    if (fullscreenElement()) toggleFullscreen();
    dropRating();
    hideMessage();
    hideUpnext();
    swapping = true;
    var stopped = release();
    if (ended) startAnew(position());
    if (onTv()) {
      /* Where it is not reached it is replaced all the same. */
      stopped = inTime(stopTv(was.tv), STOP_WAIT_MS).then(function (last) {
        if (last && isThis(last)) at = last.position_s;
      }, function () {
        if (was.tv.play) at = was.tv.play.position_s || at;
      });
    }
    endAway(true);
    pendingStart = at;
    setLoading(true);
    return stopped.then(function () { return at; });
  }

  function isThis(what) { return String(what.rating_key) === String(item.rating_key); }

  /* What a start that failed has changed, as the sheet says it. */
  function leftBy(was) { return was.was ? ' What played on ' + was.was + ' stopped, and goes on here.' : ''; }

  /* What was chosen is not wanted any more. */
  function dropAttempt() {
    var was = attempt;
    attempt = null;
    if (was.abort) was.abort.abort();
    playOn.cancel();
  }

  /* Nothing came of it: go on here, at the place, or as it was `held` before. */
  function goOnHere(wasPlaying, held) {
    var at = position();
    swapping = true;
    release();
    if (held) {
      /* Still not known to be nowhere else. */
      held.told = true;
      holding = held;
      pendingStart = at;
      showAway();
      showMessage(held.says, playAnyway);
      return;
    }
    wantPlaying = wasPlaying;
    startStream(at);
    showAway();
  }

  /* A way of the browser's, in the press for it; `chosen` is told once a TV was picked. */
  function startWay(way, chosen) {
    var mine = attempt = { way: way, name: way.label, opened: false, played: false, was: '', held: null, abort: null, stream: null, data: null };
    pressedPlay();
    return way.start({
      title: titleNow(),
      position_s: position(),
      open: function () { return openFor(mine, chosen); },
    }).then(function (elsewhere) {
      if (attempt !== mine) {
        elsewhere.stop();
        throw coded('cancelled');
      }
      attempt = null;
      follow(way, elsewhere, mine.stream, mine.data);
    }, function (err) {
      if (attempt === mine) {
        attempt = null;
        if (mine.opened) goOnHere(mine.played, mine.held);
      }
      err.left = leftBy(mine);
      throw err;
    });
  }

  function openFor(mine, chosen) {
    if (attempt !== mine) return Promise.reject(coded('cancelled'));
    var asks = tvQuality();
    var at;
    var late;
    mine.was = away ? awayName() : '';
    mine.held = holding;
    mine.opened = true;
    mine.played = wantPlaying;
    chosen();
    var stopped = stopHere();
    showAway();
    /* Asked for while the stream here stops, which may wait seconds on a TV: only the place
       comes from the stop. */
    mine.abort = new AbortController();
    late = setTimeout(function () { mine.abort.abort(); }, START_WAIT_MS);
    var started = MM.api.post(CAST_URL, Object.assign(startBody(mine.way), { quality: asks }), { signal: mine.abort.signal });
    return Promise.all([stopped, started]).then(function (both) {
      var data = both[1];
      at = both[0];
      clearTimeout(late);
      if (attempt !== mine) {
        stopOnServer(data.stream_id);
        throw coded('cancelled');
      }
      streamId = data.stream_id;
      mine.data = data;
      mine.quality = asks;
      mine.stream = streamOf(data, at, false);
      return mine.stream;
    }, function (err) {
      clearTimeout(late);
      if (err.name === 'AbortError') throw coded(attempt === mine ? 'network_error' : 'cancelled');
      throw err.code ? err : coded(err.error || 'failed');
    });
  }

  /* A stream's answer as its way is given it. */
  function streamOf(data, at, paused) {
    return {
      stream_id: data.stream_id,
      url: window.location.origin + data.url,
      expires_in_s: data.expires_in_s,
      position_s: at,
      saved_s: anew,
      duration_s: data.duration_s || item.duration_s,
      paused: paused,
      quality: data.quality,
      audio: data.audio,
      subtitle: data.subtitle,
      subtitle_tracks: data.subtitle_tracks,
      subtitle_vtt: data.subtitle_vtt,
      text_subtitles: data.text_subtitles,
      text_subtitles_windowed: data.text_subtitles_windowed,
      title: titleNow(),
    };
  }

  /* What plays elsewhere takes the video's place here. */
  function follow(way, elsewhere, stream, data) {
    here = { rows: rows, quality: quality, override: override };
    quality = data.quality || 'auto';
    override = null;
    away = { way: way, play: elsewhere };
    rows = awayRows();
    awayBefore = data.previous || null;
    good = streamChoice = choice();
    starting = false;
    streamId = stream.stream_id;
    pendingStart = stream.position_s;
    lastTime = null;
    savedAs = null;
    wantPlaying = !stream.paused;
    clearTrouble();
    dropGone();
    useVideo(elsewhere.media);
    streamPlayed = video.readyState >= 3;
    /* A TV's stream has none. */
    takePreviews(null);
    nextThumb();
    dropFrames();
    elsewhere.onGone(function (why) { if (away && away.play === elsewhere) letGo(why); });
    buildQualityMenu();
    takeQualities(data);
    takeTracks(data);
    keepWith();
    // Again: a Chromecast names its tracks only once it has been told what the title has.
    showTracks();
    swapping = false;
    render();
    showAway();
    var plays = !video.paused && video.readyState >= 3;
    playAsWanted();
    if (plays) onPlaying();
    /* As after a start here: a change this video never started again for ends with what the TV was
       given, and what was picked behind it follows. */
    switched(data);
    pickQueued();
  }

  var awayBefore = null; // the episode before, as the Chromecast's stream answer named it
  function keepWith() {
    if (!away.play.keep) return;
    var after = next && /^\/watch\/play\/([0-9]+)/.exec(next.href);
    away.play.keep({
      quality: quality, subtitle: subtitle, played_s: Math.round(playedS),
      given: given, markers: markers, chapters: chapters, next: after ? { rating_key: after[1], label: next.label, missing: next.missing } : null,
      missing: next ? null : nextMissing,
      previous: awayBefore, auto_skip: autoSkip,
    });
  }

  /* Another stream of the same play: a new choice, the next episode, one that ended. */
  function loadAway(data) {
    var gen = generation;
    awayBefore = data.previous || null;
    if (aimS !== null) pendingStart = aimS;
    dropAim();
    var stream = streamOf(data, pendingStart, !wantPlaying);
    swapping = true;
    away.play.load(stream).then(function () {
      if (gen !== generation) return;
      // Another, where the TV had to have the subtitle drawn into its picture.
      streamId = stream.stream_id;
      /* Moved on meanwhile. */
      if (pendingStart !== null && Math.abs(pendingStart - stream.position_s) > 1) video.currentTime = pendingStart;
      swapping = false;
      keepWith();
      showTracks();
      playAsWanted();
    }, function () {
      if (gen !== generation) return;
      swapping = false;
      streamGone();
    });
  }

  /* Also how a way says that its TV does not answer, and that it does again. */
  ['waiting', 'canplay'].forEach(function (name) { onVideo(name, paintAway); });

  onVideo('error', function () {
    if (away && streamId && !starting && !swapping) streamGone();
    else if (hls && fromTicket() && streamId && !starting && !swapping) askAfterTv();
  });

  /* An AirPlay TV was refused: hls.js is stopped and hears of nothing, so the server is asked
     whether the stream is there, and a stream taken by another page or gone ends as ever. One
     Plex no longer serves, as after it ended a paused one by itself, starts again. Where no
     answer of the server's comes, as while mediaman restarts, it is asked again a little later. */
  var TV_ASK_FIRST_MS = 1000;
  var TV_ASK_MAX_MS = 8000;
  var TV_ASK_FOR_MS = 120000;
  var TV_ASK_WAIT_MS = 5000;
  function askAfterTv() {
    var id = streamId;
    var wait = TV_ASK_FIRST_MS;
    var until = Date.now() + TV_ASK_FOR_MS;
    function later() {
      if (id !== streamId || Date.now() + wait > until) return;
      setTimeout(askPlaylist, wait);
      wait = Math.min(wait * 2, TV_ASK_MAX_MS);
    }
    function askPlaylist() {
      if (id !== streamId) return;
      var abort = window.AbortController ? new AbortController() : null;
      var over = false;
      /* An ask that hangs is one that failed. */
      var timer = setTimeout(function () {
        if (abort) abort.abort();
        failed();
      }, TV_ASK_WAIT_MS);
      function failed() {
        if (over) return;
        over = true;
        clearTimeout(timer);
        later();
      }
      fetch(playlistUrl, { credentials: 'same-origin', cache: 'no-store', signal: abort ? abort.signal : undefined }).then(function (resp) {
        if (resp.status !== 410 && resp.status < 500) return [resp.status, null];
        return resp.text().then(function (text) { return [resp.status, text]; });
      }).then(function (got) {
        if (over) return;
        over = true;
        clearTimeout(timer);
        var status = got[0];
        var answer = null;
        try { answer = JSON.parse(got[1]); } catch (e) { /* none of the server's own */ }
        if (id !== streamId) return;
        if (status === 410) streamEnded(answer);
        else if (status < 500) return;
        else if (answer && answer.error === 'unreachable') streamGone();
        /* A proxy's page, or the server's own while it starts. */
        else if (!answer || status === 503) later();
      }, failed);
    }
    askPlaylist();
  }

  /* No longer elsewhere; with `stop` what plays there is ended. */
  function endAway(stop) {
    var was = away;
    if (!was) return;
    away = null;
    clearTimeout(tvTimer);
    if (was.play) {
      rows = here.rows;
      quality = here.quality;
      override = here.override;
      good = choice();
      useVideo(local);
      if (stop) was.play.stop();
      buildQualityMenu();
    }
    here = null;
    subtitle = subtitleGood = null;
    audio = audioGood = null;
    showLost(false);
    showAway();
  }

  /* It ended elsewhere by itself. */
  function letGo(why) {
    var name = awayName();
    var ended = video.ended;
    var at = ended ? 0 : position();
    hideUpnext();
    var goesOn = wantPlaying || Date.now() - pausedThereAt < LET_GO_MS;
    swapping = true;
    release();
    if (ended) startAnew(position());
    if (why !== 'back') goneFrom = { name: name };
    endAway(false);
    pendingStart = at;
    if (why === 'back' && !ended) {
      wantPlaying = goesOn;
      startStream(at);
      return;
    }
    restHere();
    if (why !== 'back') showOver('way', null, name, why);
  }

  /* Nothing plays, here or elsewhere, until a press. */
  function restHere() {
    wantPlaying = false;
    swapping = false;
    setLoading(false);
    render();
    showPlayState();
    showWait();
  }

  function bringHere() {
    pressedPlay();
    hideUpnext();
    if (opening()) {
      dropAttempt();
      goOnHere(true);
    } else if (onTv()) {
      leaveTv(function (at) {
        wantPlaying = true;
        swapping = true;
        startStream(at);
        toast('Playing here again from ' + fmt(at) + '.');
      });
    } else if (away) {
      var ended = video.ended;
      var at = ended ? 0 : position();
      var note = away.way.hereNote;
      swapping = true;
      release();
      if (ended) startAnew(position());
      endAway(true);
      wantPlaying = true;
      startStream(at);
      toast('Playing here again from ' + fmt(at) + '.' + (note ? ' ' + note : ''));
    }
  }

  function stopAway() {
    hideUpnext();
    if (opening()) {
      dropAttempt();
      release();
      showAway();
      restHere();
    } else if (onTv()) {
      leaveTv(stoppedAt);
    } else if (away && video.ended && !starting) {
      release();
      endAway(true);
      leaveAtEnd();
    } else if (away) {
      var at = position();
      swapping = true;
      release();
      endAway(true);
      stoppedAt(at);
    }
  }

  function stoppedAt(at) {
    // The ask for a press says where it carries on from; else a remote that stopped it says so.
    var said = waitsForPress || remoteStopped;
    remoteStopped = false;
    pendingStart = at;
    restHere();
    els.play.focus();
    if (!said) toast(at || anew === null ? 'Stopped. Your place is saved at ' + fmt(at) + '.' : 'Stopped.');
  }

  /* The remote on this page stopped the TV: it is looked at now, not at its next turn. The remote
     says so itself, unless this page asks for a press (true), which says where it carries on from. */
  var remoteStopped = false;
  MM.tvStopped = function (id, back) {
    if (!onTv() || String(away.tv.id) !== String(id)) return false;
    remoteStopped = true;
    pressUndo = waitsForPress ? back : null;
    lookAtTv();
    return waitsForPress;
  };

  /* A paused TV asks for nothing, and what nothing asks for is ended: the place once more, and
     nothing played since, counts as use and as no save. */
  setInterval(function () {
    if (!away || !away.play || !streamId || !hasPlayed || !video.paused || video.ended || swapping) return;
    var place = { position_s: Math.round((anew === null ? position() : anew) * 10) / 10, played_s: 0 };
    MM.api.post('/api/watch/progress', withStream(place)).catch(function () { /* found out as it plays on */ });
  }, KEEP_EVERY_MS);

  /* ---- a TV with a page of its own ---- */

  var tvTimer = null;
  var tvBackUntil = 0;
  var tvLeaving = false;

  function tvUrl(tv) { return '/api/tvs/' + encodeURIComponent(tv.id); }

  function stopTv(tv) {
    var body = { kind: 'stop' };
    if (tv.play && tv.play.play_id) body.play_id = tv.play.play_id;
    return MM.api.post(tvUrl(tv) + '/commands', body).then(function (data) {
      return data.tv && data.tv.last;
    }, function (err) {
      if (err && err.error === 'not_playing') return tv.last || null;
      throw err;
    });
  }

  /* End it there, and `then` go on from its place. */
  function leaveTv(then) {
    var tv = away.tv;
    if (tvLeaving) return;
    tvLeaving = true;
    stopTv(tv).then(function (last) {
      tvLeaving = false;
      if (!onTv()) return;
      if (last && !isThis(last)) {
        /* It has gone on to another episode. */
        window.location.href = '/watch/play/' + encodeURIComponent(last.rating_key) + '?resume=1';
        return;
      }
      endAway(false);
      then(last ? last.position_s : position());
    }, function (err) {
      tvLeaving = false;
      if (err && err.error === 'stale') {
        /* It has been given something else: that is not stopped unasked. */
        lookAtTv();
        if (window.UIFeedback) window.UIFeedback.error('Something else plays on the TV now.');
        return;
      }
      if (window.UIFeedback) window.UIFeedback.error(MM.api.messageOf(err, 'That didn’t work. Try again.'));
    });
  }

  function watchTv() {
    clearTimeout(tvTimer);
    tvTimer = setTimeout(lookAtTv, pageHidden() ? TV_HIDDEN_MS : root.classList.contains('is-begun') ? TV_EVERY_MS : TV_BEGINS_MS);
  }

  function lookAtTv() {
    var tv = away.tv;
    clearTimeout(tvTimer);
    MM.api.get(tvUrl(tv)).then(function (data) {
      if (!onTv() || away.tv.id !== tv.id || tvLeaving) return;
      var tvPlay = data.tv.play;
      if (!tvPlay && !data.tv.last && data.tv.boot !== tv.boot) {
        // mediaman restarted under the TV, which goes on by itself in a moment.
        if (!tvBackUntil) tvBackUntil = Date.now() + TV_BACK_MS;
        if (Date.now() < tvBackUntil) return;
      }
      tvBackUntil = 0;
      away.tv = data.tv;
      // Where it stands there is the place to go on from, should the TV be lost.
      if (tvPlay && isThis(tvPlay) && typeof tvPlay.position_s === 'number') pendingStart = tvPlay.position_s;
      if (tvPlay) paintAway();
      else tvOver(data.tv.last);
    }, function (err) {
      if (!onTv() || tvLeaving) return;
      if (err && (err.status === 404 || err.status === 410)) tvOver(err.data && err.data.last, err.error);
    }).then(function () { if (onTv()) watchTv(); });
  }

  function tvOver(last, code) {
    var tv = away.tv;
    var why = code || last && last.reason;
    if (why !== 'stopped') goneFrom = { name: tv.name };
    endAway(false);
    if (last && isThis(last)) pendingStart = last.position_s;
    if (why === 'stopped') {
      stoppedAt(position());
      return;
    }
    restHere();
    showOver('tv', tv, tv.name, why);
  }

  /* ---- no longer answering, and over ---- */

  function dropGone() {
    if (!goneFrom) return;
    goneFrom = null;
    showAway();
  }

  function closeGone() {
    dropGone();
    hideMessage();
    showPlayState();
    els.play.focus();
  }

  /* While it may come back. */
  function showLost(on) {
    var tv = onTv() ? away.tv : null;
    var line = on ? LOST_LINES[!tv ? (away.play.quiet ? 'quiet' : 'way') : 'tv'] : '';
    if (on === lostShown) {
      /* Back but silent, or gone again: the same card, with the words that are true now. */
      if (on && line !== lostLine && els.messageLine.textContent === lostLine) els.messageLine.textContent = lostLine = line;
      return;
    }
    lostShown = on;
    lostLine = line;
    if (!on) {
      hideMessage();
      return;
    }
    var acts = [['Bring it here', bringHere], ['Stop', stopAway]];
    if (tv) acts.unshift(['Try again', lookAtTv]);
    showMessage(awayName() + ' stopped answering', null, { line: line, acts: acts });
  }

  /* What it played on has let go of it. */
  function showOver(kind, tv, name, why) {
    var after = position() ? ' at ' + fmt(position()) : '';
    var way = kind === 'way';
    var lines = {
      lost: [name + ' stopped answering', way ? 'It was off or away from the network for 2 minutes, so it stopped' + after + '.'
        : 'It was off, asleep or away from its browser for 2 minutes, so it stopped' + after + '.'],
      taken: ['Someone else is using ' + name, (way ? 'They started something on it, and yours stopped' : 'They paired it, and yours stopped') + after + '.'],
      unpaired: [name + ' was unpaired', 'It was unpaired in Settings, or in your Profile, or on the TV. To use it again, pair it.'],
      moved: ['You’re watching on another device', 'It goes on there, so ' + name + ' stopped' + after + '.'],
      still: [name + ' stopped by itself', 'Nobody answered, so it stopped' + after + '.'],
      silent: [name + ' stopped answering', 'It came back, but said nothing of what it plays for 10 minutes. It may still be playing there.'],
      signed_out: [name + ' stopped', 'You signed out everywhere, which ends what plays on a TV.'],
    }[why] || [name + ' stopped', 'Yours stopped' + after + '.'];
    var acts = [['Bring it here', function () { tryAgain(); }], ['Close', closeGone]];
    if (why === 'moved') acts.reverse();
    if (tv && (why === 'lost' || why === 'still')) {
      acts.unshift([why === 'lost' ? 'Try again' : 'Continue watching', function () { playOnAgain(tv); }]);
    }
    showMessage(lines[0], playHere, { line: lines[1], acts: acts });
  }

  /* On the same TV, from the place it was left at. */
  var askingTv = false;
  function playOnAgain(tv) {
    if (askingTv) return;
    askingTv = true;
    pressedPlay();
    MM.api.post(tvUrl(tv) + '/play', playHost.what()).then(function (data) {
      askingTv = false;
      if (!goneFrom) return;
      hideMessage();
      dropGone();
      followTv(data.tv);
    }, function (err) {
      askingTv = false;
      if (window.UIFeedback) window.UIFeedback.error(tv.name + (err && err.error === 'tv_off' ? ' isn’t answering yet.' : ' didn’t start. Try again in a moment.'));
    });
  }

  document.addEventListener('visibilitychange', function () { if (onTv() && !pageHidden()) watchTv(); });

  /* ---- showing that it plays elsewhere ---- */

  function setText(el, text) { if (el.textContent !== text) el.textContent = text; }

  function showAway() {
    var on = isAway();
    if (on) hideWait();
    var plays = !!away && !!away.play;
    var silent = plays && video.canVolume === false;
    root.classList.toggle('is-on-tv', onTv() || !!goneFrom && !opening());
    root.classList.toggle('is-gone', !!goneFrom && !opening());
    root.classList.toggle('has-no-volume', silent);
    els.away.hidden = !on;
    els.awayEnd.hidden = !on || !!goneFrom && !opening();
    els.noVolume.hidden = !silent;
    showTracks();
    els.openRemote.hidden = !(onTv() && MM.tvRemote);
    els.bring.classList.toggle('player-pill--primary', els.openRemote.hidden);
    if (on) {
      root.querySelectorAll('[data-away-art]').forEach(function (img) {
        if (img.getAttribute('src') !== pictureUrl()) {
          img.hidden = true;
          img.setAttribute('src', pictureUrl());
        }
      });
    }
    closeMenus();
    showVolume();
    showSkip();
    paintAway();
    showControls();
  }
  root.querySelectorAll('[data-away-art]').forEach(function (img) {
    img.addEventListener('load', function () { img.hidden = false; });
  });

  var lowScreen = window.matchMedia('(max-height: 520px)');
  /* What stands over the picture of where it plays keeps clear of the bar and of the words under it.
     The next episode's card goes under the words where it can; where a card would meet them, or has
     no room over them, they give way. */
  function placeCards() {
    if (!isAway()) return;
    function set(name, px) { root.style.setProperty(name, Math.max(0, Math.round(px)) + 'px'); }
    var low = lowScreen.matches;
    var head = q('.player-top').getBoundingClientRect().bottom;
    var say = q('.player-away-say').getBoundingClientRect();
    var card = 0;
    if (shown(els.rate)) card = els.rate.scrollHeight;
    if (upnextOpen()) {
      var tall = els.upnext.scrollHeight;
      /* Over the credits the bar is still there to keep clear of; at the end only the way out is. */
      var floor = (video.ended ? els.awayEnd : q('.player-seek-row')).getBoundingClientRect().top;
      var under = !low && say.bottom + 20 + tall + 12 <= floor;
      els.upnext.classList.toggle('is-under', under);
      set('--away-under', say.bottom + 20);
      if (!under && window.innerWidth < 1200) card = Math.max(card, tall);
    }
    var over = low || card > say.top - 14 - head;
    var foot = over ? q('.player-bottom').getBoundingClientRect().top : say.top - 14;
    root.style.setProperty('--away-foot', Math.max(12, Math.round(window.innerHeight - foot)) + 'px');
    set('--away-head', head);
    set('--away-row', window.innerHeight - q('.player-seek-row').getBoundingClientRect().top + 14);
    var asks = shown(els.message) && els.message.getBoundingClientRect();
    var meets = asks && asks.bottom + 12 > say.top && asks.top - 12 < say.bottom;
    root.classList.toggle('is-wordless', !!meets || over && card > 0);
  }
  els.away.addEventListener('animationend', placeCards);
  els.message.addEventListener('animationend', placeCards);
  window.addEventListener('resize', placeCards);
  root.addEventListener('scroll', placeCards);
  if (window.ResizeObserver) {
    var sizes = new ResizeObserver(placeCards);
    /* No card itself, whose size placing it may change. */
    [q('.player-top'), q('.player-away-say'), q('.player-bottom'), els.rateSet].forEach(function (el) { sizes.observe(el); });
  }

  /* A row of controls with no room for them all gives up the mute first, as the phone's own
     buttons mute too, then shortens its pills, then reaches out to the screen's edges, and last
     gives up the skips, as the bar seeks. */
  var controlRow = q('.player-controls');
  var FITS = ['is-snug', 'is-tight', 'is-to-edge', 'is-crowded'];
  function fitRow() {
    FITS.forEach(function (name) { controlRow.classList.remove(name); });
    for (var i = 0; i < FITS.length && controlRow.scrollWidth > controlRow.clientWidth; i++) controlRow.classList.add(FITS[i]);
  }
  if (window.ResizeObserver) {
    /* Its children too: a control shown, hidden or relabelled leaves the row's own size as it was. */
    /* In the next frame: changing a step changes the row's size, and WebKit logs a loop otherwise. */
    var rowSizes = new ResizeObserver(function () { window.requestAnimationFrame(fitRow); });
    [controlRow].concat(Array.prototype.slice.call(controlRow.children)).forEach(function (el) { rowSizes.observe(el); });
  }

  function paintAway() {
    var on = isAway();
    root.classList.toggle('is-away', on);
    var tv = onTv() ? away.tv : null;
    var over = !!goneFrom && !opening();
    /* A start that failed: nothing is on its way. */
    var stuck = !!away && !!away.play && !streamId && !starting && !streamPlayed && shown(els.message) && tryAgain !== tryLost;
    var begins = !over && !stuck && (opening() || (tv ? !tv.play || /^(starting|loading)$/.test(tv.play.state) : on && (starting || swapping || !streamPlayed)));
    var ended = on && !begins && !over && (tv ? tv.play.state === 'ended' : video.ended);
    var failed = stuck && !ended || !!tv && !!tv.play && tv.play.state === 'failed';
    var isLost = !opening() && (tv ? !tv.on && tv.lost_s !== null && tv.lost_s !== undefined : !!away && !!away.play && !!away.play.lost);
    var paused = on && !begins && !over && !ended && (tv ? tv.play.state === 'paused' : video.paused);
    root.classList.toggle('is-begun', on && !begins);
    root.classList.toggle('is-ended', ended && !tv);
    root.classList.toggle('is-away-paused', paused);
    root.classList.toggle('is-lost', isLost);
    root.querySelectorAll('[data-away-idle]').forEach(function (el) { el.inert = opening() || isLost || over; });
    els.awayEnd.inert = isLost;
    /* The card that says so has the same buttons. */
    els.awayEnd.style.visibility = isLost ? 'hidden' : '';
    showLost(isLost);
    if (!on) return;
    var says = begins ? 'Starting on ' : ended ? 'Finished on ' : paused ? 'Paused on ' : 'Playing on ';
    if (failed) says = 'Couldn’t play on ';
    if (over) says = 'Was playing on ';
    setText(els.awayOn, isLost && !over ? awayName() + ' isn’t answering' : says + awayName());
    var hint = 'You can lock or close this device. The TV carries on.';
    if (isLost || over) hint = position() || anew === null ? 'Your place is saved at ' + fmt(position()) + '.' : 'Your place is kept.';
    else if (failed) hint = 'Your place is kept.';
    else if (begins) hint = 'Starting. This can take a few seconds.';
    else if (ended && upnextOpen() && next) hint = autoplay && countdownTimer !== null ? (away.play && away.play.carriesOn ? 'The next episode starts by itself, even if you leave this page.' : 'Keep this page open for the next episode.') : awayName() + ' waits for you to choose.';
    else if (ended) hint = awayName() + ' is ready for something else.';
    else if (tv && !isThis(tv.play)) hint = 'It plays ' + [tv.play.title, tv.play.episode_title].filter(Boolean).join(', ') + ' now.';
    else if (away.play && away.play.carriesOn) hint = 'You can leave this page. The TV carries on.';
    else if (away.play) hint = 'Keep this page open. ' + away.way.label + ' stops when you leave it.';
    setText(els.awayHint, hint);
    setText(els.bring, ended && !tv ? 'Play again' : 'Stop and bring it here');
    if (ended && !tv && !els.bring.firstElementChild) els.bring.insertBefore(MM.dom.icon('i-rotate-right'), els.bring.firstChild);
    setText(els.stopAway, ended && !tv ? 'Disconnect' : 'Stop');
    placeCards();
  }

  /* ---- audio and subtitles ------------------------------------------- */

  var chooser = MM.tracks ? MM.tracks.create({
    wraps: [els.tracks, els.tracksTop],
    root: root,
    opening: function () {
      closeMenus();
      showControls();
      // Once the chooser is in the page, before it is drawn.
      Promise.resolve().then(function () {
        // The last: one closed a moment ago may still be on its way out.
        var boxes = root.querySelectorAll('.player-av');
        if (boxes.length) keepInside(boxes[boxes.length - 1]);
      });
      // On a phone the note would lie over the sheet's head: it comes back as the sheet goes.
      if (pressNote) window.UIFeedback.dismiss(pressNote);
      pressNote = null;
    },
    closed: function () { sayPress(); },
    placed: keepInside,
    depth: holdViews,
    pick: pickTracks,
    loud: pickLoud,
  }) : null;
  swellPills(root);

  /* Reduce loud sounds: the server levels the sound of each stream it starts for a person who
     has it on, so it is the same here, on a TV and on a Chromecast. A change starts the stream
     again where it is. */
  var LOUD_UNSAVED = 'Couldn’t change Reduce loud sounds. Try again.';
  var LOUD_BROKEN = 'Reduce loud sounds isn’t working on this video. The sound plays as normal.';
  var loudOn = false;       // the person's setting
  var loudPicked = false;   // changed on this page, over what the server said
  var loudBusy = false;     // a change is not answered yet: presses meanwhile do nothing
  var loudAvailable = null; // whether this server can level at all; null until it has said
  var loudHeard = null;     // what the stream last said of its sound
  var loudBroken = false;   // the stream said it could not level its sound, and that was said

  function loudState() { return { on: loudOn, available: loudAvailable !== false, busy: loudBusy }; }

  function pickLoud(on) {
    if (loudBusy || loudAvailable === false || on === loudOn) { showTracks(); return; }
    var was = loudOn;
    loudOn = on;
    loudPicked = true;
    loudBusy = true;
    showTracks();
    MM.api.put('/api/account/playback', { reduce_loud: on }).then(function (data) {
      loudBusy = false;
      if (data && data.loud_available === false) loudAvailable = false;
      showTracks();
      /* A TV of mediaman's is started again by the server; with no stream, the next reads it. */
      if (onTv() || !streamId && !starting || loudAvailable === false) return;
      pressedPlay();
      trackHold = !away;
      restartStream(true);
    }, function () {
      loudBusy = false;
      loudOn = was;
      showTracks();
      if (window.UIFeedback) window.UIFeedback.error(LOUD_UNSAVED);
    });
  }

  /* With no word of it, the server is taken to level. */
  function takeLoud(defaults) {
    loudAvailable = !defaults || defaults.loud_available !== false;
    sayLoud();
    if (loudPicked || !defaults || typeof defaults.reduce_loud !== 'boolean') return;
    loudOn = defaults.reduce_loud;
  }

  /* What a start or a save says of the stream's sound. */
  function heardLoud(state) {
    if (typeof state !== 'string') return;
    var was = levelled();
    loudHeard = state;
    sayLoud();
    /* The Original row says whether its sound is converted. */
    if (levelled() !== was && rows.length) buildQualityMenu();
  }

  /* Whether the server levels the sound of what plays. */
  function levelled() { return loudHeard === 'on'; }

  /* Said once while it stays so, once the server has said whether it can level at all: not where
     the switch already says it cannot. */
  function sayLoud() {
    if (loudAvailable === null) return;
    var broken = loudAvailable && (loudHeard === 'unavailable' || loudHeard === 'failed');
    if (broken && !loudBroken && window.UIFeedback) window.UIFeedback.toast(LOUD_BROKEN, { variant: 'info' });
    loudBroken = broken;
  }

  function tracksUrl(key) { return '/api/watch/tracks/' + encodeURIComponent(key); }

  function trackState() {
    return Object.assign({ title: item.title, series: !!showHref, on: away && away.play ? awayName() : null, art: pictureUrl(), loud: loudState() }, tracks,
      away && away.play && away.play.tracked && away.play.tracked());
  }

  /* The chooser, where it may change what plays: not while a TV with a remote of its own plays it,
     nor while it begins elsewhere. */
  function showTracks() {
    if (!chooser) return;
    var mine = !!tracks && tracks.key === String(item.rating_key) && !opening() && (!away || !!away.play);
    chooser.set(mine ? trackState() : null);
  }

  /* The tracks a start's answer says the title has, and those it plays. */
  function takeTracks(data) {
    var key = String(item.rating_key);
    var was = tracks && tracks.key === key ? tracks : {};
    if (!Array.isArray(data.audio_tracks) && !Array.isArray(data.subtitle_tracks)) {
      tracks = null;
    } else {
      tracks = {
        key: key,
        audio: data.audio || null,
        subtitle: data.subtitle || null,
        audio_tracks: data.audio_tracks || [],
        subtitle_tracks: data.subtitle_tracks || [],
        // Only where this page draws them: else every subtitle would read as giving up Original.
        text_subtitles: !away && DRAWS_TEXT ? data.text_subtitles || [] : null,
        // null till the server has said whether a choice is kept for the title.
        remembered: typeof was.remembered === 'boolean' ? was.remembered : null,
        keptSubtitle: was.keptSubtitle || null,
        defaults: was.defaults || null,
      };
    }
    if (away) {
      subtitleGood = subtitle;
      audioGood = audio;
      given = tracks && {
        audio: tracks.audio, subtitle: tracks.subtitle,
        audio_tracks: tracks.audio_tracks, subtitle_tracks: tracks.subtitle_tracks,
      };
    }
    showTracks();
    if (tracks) askTracks();
    // What the quality menu says of signs and songs follows the subtitles that play.
    if (!away) buildQualityMenu();
  }

  /* Whether a choice is kept for the title, and what the person's defaults are, for the chooser's foot. */
  function askTracks() {
    var key = tracks.key;
    if (askedTracks === key) return;
    askedTracks = key;
    MM.api.get(tracksUrl(key)).then(function (data) {
      if (!data || typeof data.remembered !== 'boolean') { takeLoud(null); return; }
      keptTracks(key, data);
    }, function () {
      if (askedTracks === key) askedTracks = null;
      takeLoud(null);
    });
  }

  function keptTracks(key, data) {
    if (!tracks || tracks.key !== key) return;
    tracks.remembered = data.remembered;
    // What is kept for the subtitles, as the server gave it, to be given back as it is.
    tracks.keptSubtitle = data.remembered_subtitle_choice || null;
    tracks.defaults = data.defaults || null;
    takeLoud(tracks.defaults);
    autoSkip = !!tracks.defaults && tracks.defaults.auto_skip === true;
    /* A Chromecast left playing skips them by itself once this page is closed. */
    if (away && away.play) keepWith();
    showSkip();
    showTracks();
  }

  function sameTracks(a, b) { return (a.audio || null) === (b.audio || null) && (a.subtitle || null) === (b.subtitle || null); }

  /* A pick in the chooser: kept for the title, then the stream starts again where it is, with it. */
  function pickTracks(change) {
    if (!tracks) return;
    // Subtitles picked are the person's own, kept for the title.
    if (change.audio === undefined) signsOffFor = null;
    var key = tracks.key;
    if (trackSwitch || switching || !streamId) {
      /* Made while the stream starts again: it follows once that has started, for this title. */
      queuedPick = { key: key, change: change };
      return;
    }
    var what = change.reset ? 'reset' : change.audio !== undefined ? 'audio' : 'subtitle';
    var mine = trackSwitch = {
      key: key,
      what: what,
      before: { audio: tracks.audio, subtitle: tracks.subtitle, remembered: tracks.remembered, keptSubtitle: tracks.keptSubtitle },
    };
    chooser.changing(true);
    var body = what === 'audio' ? { audio: change.audio } : change.choice ? { subtitle_choice: change.choice } : { subtitle: change.subtitle };
    (what === 'reset' ? MM.api.delete(tracksUrl(key)) : MM.api.put(tracksUrl(key), body)).then(function (data) {
      if (trackSwitch !== mine) return;
      data = data || {};
      if (typeof data.remembered === 'boolean') keptTracks(key, data);
      var askedFor = what === 'audio' ? change.audio : mine.before.audio;
      var sub = what === 'subtitle' ? (change.subtitle === 'off' ? null : change.subtitle) : mine.before.subtitle;
      mine.want = {
        audio: data.audio !== undefined ? data.audio || null : askedFor,
        subtitle: data.subtitle !== undefined ? data.subtitle || null : sub,
      };
      // Original's signs and songs stay off for this play, whatever the new audio's language has.
      if (what === 'audio' && !away && signsOffFor === item.rating_key && asked() === 'original') mine.want.subtitle = null;
      // A Chromecast starting meanwhile has the video: nothing starts here.
      if (sameTracks(mine.want, mine.before) || opening()) {
        trackSwitch = null;
        chooser.changing(false);
        showTracks();
        tellTracks(mine);
        return;
      }
      if (away) {
        /* "off" is kept on to the next episodes: sent only for Off picked. Otherwise none is
           named, and the server starts what is kept for the person. */
        audio = mine.want.audio;
        subtitle = mine.want.subtitle || (change.subtitle === 'off' ? 'off' : null);
        /* Another subtitle alone may be shown on the TV as it plays on. */
        var shown = mine.want.audio === mine.before.audio && away.play && away.play.retrack && away.play.retrack(mine.want.subtitle || 'off');
        if (shown) { retracked(mine, shown); return; }
      }
      pressedPlay();
      trackHold = !away;
      // Other subtitles may let the original play, or keep it from playing.
      if (!away) offered = null;
      restartStream(true);
    }, function () {
      if (trackSwitch !== mine) return;
      trackSwitch = null;
      chooser.changing(false);
      showTracks();
      if (window.UIFeedback) window.UIFeedback.error(MM.tracks.said(what, trackState(), true));
    });
  }

  function retracked(mine, shown) {
    shown.then(function () {
      if (trackSwitch !== mine) return;
      tracks.subtitle = given.subtitle = mine.want.subtitle;
      subtitleGood = subtitle;
      keepWith();
      showTracks();
      switched(mine.want);
      pickQueued();
    }, function () {
      if (trackSwitch === mine) restartStream(true);
    });
  }

  /* What the new stream plays: the tracks asked for, or, where Plex would not play them, the old
     ones again, also as what is kept. */
  function switched(data) {
    var mine = trackSwitch;
    if (!mine || !mine.want) return;
    trackSwitch = null;
    chooser.changing(false);
    var plays = { audio: data.audio || null, subtitle: data.subtitle || null };
    if (data.audio === undefined || sameTracks(plays, mine.want)) {
      tellTracks(mine);
      return;
    }
    var text = MM.tracks.said(mine.what, Object.assign(trackState(), mine.before), true);
    queuedPick = null;
    putBack(mine).then(function () {
      if (sameTracks(plays, mine.before) || String(item.rating_key) !== mine.key) return;
      if (away) {
        audio = mine.before.audio;
        // None named starts what is kept, which putBack has just put back.
        subtitle = mine.before.subtitle || null;
      }
      restartStream(true);
    });
    if (window.UIFeedback) window.UIFeedback.error(text);
  }

  /* The subtitles kept before a change, given back as the server gave them; not known, none is
     named, as Off would hide every episode's signs and songs. */
  function keptSubtitle(b) {
    return b.keptSubtitle ? { subtitle_choice: b.keptSubtitle } : { subtitle: null };
  }

  /* The choice as it was before a change that did not take. Where it is not known whether one was
     kept, nothing is wiped. */
  function putBack(mine) {
    var key = mine.key;
    var b = mine.before;
    var done = b.remembered === false || (mine.what === 'reset' && !b.remembered) ? MM.api.delete(tracksUrl(key))
      : MM.api.put(tracksUrl(key), mine.what === 'audio' ? { audio: b.audio } : mine.what === 'subtitle' ? keptSubtitle(b) : Object.assign({ audio: b.audio }, keptSubtitle(b)));
    return done.then(function (data) {
      if (data && typeof data.remembered === 'boolean') keptTracks(key, data);
    }, function () { /* kept as the change left it; the chooser says so */ });
  }

  /* Said once the new tracks play, with the way back. */
  function tellTracks(mine) {
    var state = trackState();
    var text = MM.tracks.said(mine.what, state, false);
    var b = mine.before;
    var undo = mine.what === 'reset' || state.on ? null : {
      label: 'Undo',
      onClick: function () {
        var kept = keptSubtitle(b);
        pickTracks(b.remembered === false ? { reset: true } : mine.what === 'audio' ? { audio: b.audio } : kept.subtitle_choice ? { choice: kept.subtitle_choice } : kept);
      },
    };
    var tell = function () {
      if (window.UIFeedback) window.UIFeedback.toast(text, undo ? { variant: 'info', action: undo } : { variant: 'info' });
    };
    if (wantPlaying && !away && !video.ended) trackNotice = tell;
    else tell();
  }

  /* ---- subtitles drawn over the picture -------------------------------- */

  /* A text subtitle the server leaves out of the picture is drawn here, as a track of the video's,
     so that the original can play with it, and the browser's own caption style applies. It comes
     in windows of the title's time, read from the file as they are asked for, one ahead. */
  var SUB_RETRY_MS = 10000;  // a window that failed is not asked for again before this
  var drawn = null;          // { key, url, size, track, loaded, asking }
  var cueTracks = {};        // a video keeps every track it is given: one for each language and label
  var unreadables = {};      // the subtitles the server could not read, started again burned in

  /* What a start says of the subtitle to draw. */
  function takeDrawn(data) {
    var key = item.rating_key + '/' + data.subtitle;
    var url = !away && data.subtitle_vtt;
    if (!url) { dropDrawn(); return; }
    // The same subtitle of a new stream has the same cues: only the address is new.
    if (drawn && drawn.key === key) {
      drawn.url = url;
      drawn.size = data.subtitle_window_s || 0;
    } else {
      dropDrawn();
      var sub = (data.subtitle_tracks || []).filter(function (t) { return t.id === data.subtitle; })[0] || {};
      // By what the browser's own menu shows of it, so that the next episode's English is the same one.
      var shownAs = (sub.language || '') + '|' + (sub.label || '');
      var track = cueTracks[shownAs] || (cueTracks[shownAs] = local.addTextTrack('subtitles', sub.label || '', sub.language || ''));
      drawn = { key: key, url: url, size: data.subtitle_window_s || 0, track: track, loaded: {}, asking: {} };
    }
    drawn.track.mode = 'showing';
    askCues();
  }

  function dropDrawn() {
    if (!drawn) return;
    var track = drawn.track;
    drawn = null;
    while (track.cues && track.cues.length) track.removeCue(track.cues[0]);
    track.mode = 'disabled';
  }

  /* The window where the video plays, then the one after it: one at a time, since the server
     reads few at once. */
  function askCues() {
    if (!drawn || away) return;
    var size = drawn.size;
    var at = size ? Math.floor(Math.max(0, position()) / size) * size : 0;
    var wanted = size ? [at, at + size] : [0];
    for (var i = 0; i < wanted.length; i++) {
      var from = wanted[i];
      if (drawn.loaded[from]) continue;
      if (!drawn.asking[from] && (!size || from < duration() || !duration())) askWindow(drawn, from);
      return;
    }
  }

  function askWindow(mine, from) {
    mine.asking[from] = true;
    var url = mine.url;
    var again = function (ms) {
      setTimeout(function () {
        delete mine.asking[from];
        if (drawn === mine) askCues();
      }, ms);
    };
    window.fetch(url + (mine.size ? '?from=' + from : ''), { credentials: 'same-origin' }).then(function (res) {
      if (drawn !== mine || mine.url !== url) { delete mine.asking[from]; return null; }
      if (res.status === 503) {
        again((parseFloat(res.headers.get('Retry-After')) || 2) * 1000);
        return null;
      }
      if (res.status === 422) {
        unreadable(mine);
        return null;
      }
      // Refused, gone or not there: asking again changes nothing, so it plays without them.
      if (res.status === 403 || res.status === 404 || res.status === 410) return null;
      if (!res.ok) { again(SUB_RETRY_MS); return null; }
      return res.text().then(function (text) {
        delete mine.asking[from];
        if (drawn !== mine) return;
        parseCues(text).forEach(function (cue) {
          lift(cue);
          mine.track.addCue(cue);
        });
        mine.loaded[from] = true;
        askCues();
      });
    }).catch(function () { again(SUB_RETRY_MS); });
  }

  /* The server could not read it after all: the same start again, which burns it into the
     picture. Once, should it say so again. */
  function unreadable(mine) {
    var again = !unreadables[mine.key];
    unreadables[mine.key] = true;
    dropDrawn();
    if (!again || !streamId || trackSwitch) return;
    // The choice of Original stands: what the server offers for it is asked again.
    offered = null;
    restartStream(true);
  }

  /* WebVTT as the server writes it: a time line, then the cue's lines. */
  function parseCues(text) {
    var out = [];
    String(text).replace(/\r\n?/g, '\n').split(/\n{2,}/).forEach(function (block) {
      var lines = block.split('\n');
      var at = lines.findIndex(function (l) { return l.indexOf('-->') >= 0; });
      if (at < 0) return;
      var times = lines[at].split('-->').map(function (t) { return seconds(t.trim().split(/\s+/)[0]); });
      var body = lines.slice(at + 1).join('\n').replace(/\n+$/, '');
      if (isNaN(times[0]) || isNaN(times[1]) || !body) return;
      out.push(new window.VTTCue(times[0], times[1], body));
    });
    return out;
  }

  /* Browsers lay cues over the whole video, its bars and all: they are kept over the foot of the
     picture, and above the controls while those show. Hung from their foot where the browser
     can; else, as in Chrome, on a line counted up from the bottom, as they grow upwards. */
  var CUE_GAP = 12;
  var HANGS = !!window.VTTCue && 'lineAlign' in window.VTTCue.prototype;
  var cueLine = 'auto';     // a percent of the video's height where cues hang, a line, or the browser's own
  var CUE_WIDTH = 80;       // percent of the video's width a cue may take, clear of its edges
  var ownFullscreen = false; // an iPhone's own full screen, which has its own controls and picture box

  function placeCues() {
    var line = cueEnd();
    if (line === cueLine) return;
    cueLine = line;
    if (!drawn) return;
    var track = drawn.track;
    for (var i = 0; track.cues && i < track.cues.length; i++) lift(track.cues[i]);
    // Chrome moves a cue already on screen only once it is shown again.
    var activeCues = Array.prototype.slice.call(track.activeCues || []);
    activeCues.forEach(function (cue) { track.removeCue(cue); track.addCue(cue); });
  }

  function cueEnd() {
    var box = local.getBoundingClientRect();
    if (ownFullscreen || !box.height || !local.videoWidth || !local.videoHeight) return 'auto';
    var high = local.videoHeight * Math.min(box.width / local.videoWidth, box.height / local.videoHeight);
    var gap = (box.height - high) / 2 + Math.max(CUE_GAP, high * 0.04);
    if (!root.classList.contains('is-idle')) gap = Math.max(gap, box.bottom - q('.player-seek-row').getBoundingClientRect().top + CUE_GAP);
    if (HANGS) return Math.round(Math.max(10, 100 - gap / box.height * 100) * 10) / 10;
    return -1 - Math.ceil(gap / (cueFont() * 1.3));
  }

  /* The size of a cue's letters as the player's ::cue rule sets it. */
  function cueFont() {
    return Math.max(17, Math.min(0.036 * window.innerHeight, 0.021 * window.innerWidth));
  }

  /* The lines a cue takes on screen, as near as can be told: Chrome puts its first on the line it is
     given and the rest below, so a cue of more lines is given a higher one. A letter is about half
     as wide as it is high. */
  function cueRows(text) {
    var lines = String(text).replace(/<[^>]*>/g, '').split('\n'), n = 0;
    var most = local.getBoundingClientRect().width * CUE_WIDTH / 100 / (cueFont() * 0.5);
    for (var i = 0; i < lines.length; i++) n += Math.max(1, Math.ceil(lines[i].length / most));
    return n;
  }

  function lift(cue) {
    cue.size = CUE_WIDTH;
    cue.snapToLines = cueLine === 'auto' || !HANGS;
    cue.line = cueLine === 'auto' || HANGS ? cueLine : cueLine - cueRows(cue.text) + 1;
    if (HANGS) cue.lineAlign = cueLine === 'auto' ? 'start' : 'end';
  }

  function seconds(stamp) {
    var parts = (stamp || '').split(':').map(Number);
    return parts.reduce(function (sum, n) { return sum * 60 + n; }, 0);
  }

  local.addEventListener('timeupdate', askCues);
  local.addEventListener('seeking', askCues);
  local.addEventListener('resize', placeCues);
  window.addEventListener('resize', placeCues);
  local.addEventListener('webkitbeginfullscreen', function () { ownFullscreen = true; placeCues(); });
  local.addEventListener('webkitendfullscreen', function () { ownFullscreen = false; placeCues(); });

  var queuedPick = null;
  function pickQueued() {
    var queued = queuedPick;
    if (!queued || trackSwitch) return;
    queuedPick = null;
    if (tracks && tracks.key === queued.key && String(item.rating_key) === queued.key) pickTracks(queued.change);
  }

  function dropSwitch() {
    trackSwitch = null;
    trackHold = false;
    trackNotice = null;
    if (chooser) chooser.changing(false);
    showTracks();
  }

  els.bring.addEventListener('click', function (e) {
    /* The second press of a double one would take back what the first began. */
    if (e.detail > 1) return;
    if (overThere()) {
      pressedPlay();
      playAgain();
    } else if (away && away.play && !away.play.carriesOn && video.ended) {
      togglePlay(true);
    } else {
      bringHere();
    }
  });
  els.stopAway.addEventListener('click', stopAway);
  els.openRemote.addEventListener('click', function () { leaveOver(function () { MM.tvRemote.open(away.tv); }); });

  q('[data-leave-stay]').addEventListener('click', function () { els.leaveCard.close(); });
  q('[data-leave-stop]').addEventListener('click', function () {
    els.leaveCard.close();
    beaconStop();
    streamId = null;
    generation++;
    endAway(true);
    goBack();
  });

  var playHost = {
    title: function () { return item.title; },
    what: function () {
      return {
        rating_key: String(item.rating_key),
        quality: tvQuality(),
        position_s: position(),
        autoplay: autoplay,
        asked_s: Math.max(0, Date.now() - pressedAt) / 1000,
      };
    },
    on: function () { return onTv() ? 'tv-' + away.tv.id : away ? away.way.id : null; },
    before: function (tv) {
      attempt = { name: tv.name, opened: true, played: wantPlaying, was: away ? awayName() : '', held: holding };
      pressedPlay();
      var stopped = stopHere();
      showAway();
      return stopped;
    },
    failed: function () {
      if (!opening()) return '';
      var was = attempt;
      attempt = null;
      goOnHere(was.played, was.held);
      return leftBy(was);
    },
    started: function (tv) {
      /* Left and come back to meanwhile, the page may have begun something else. */
      if (!opening() && (streamId || starting)) {
        swapping = true;
        release();
      }
      attempt = null;
      dropHold();
      followTv(tv);
      // The remote adds its own entry: the sheet's goes first, or the step back would take the remote's.
      if (MM.tvRemote) leaveOver(function () { MM.tvRemote.open(tv); });
    },
    startWay: startWay,
    here: bringHere,
  };

  function setupPlayOn() {
    if (!playOn) return;
    var buttons = root.querySelectorAll('[data-play-on]');
    var led = false;
    playOn.ready(function (any) {
      buttons.forEach(function (b) { b.hidden = !any && !isAway(); });
    });
    function open(b) {
      showControls();
      playOn.open(b, playHost);
      if (playOn.isOpen() && !sheetHeld) sheetHeld = onBack(function () { sheetHeld = null; playOn.close(); });
    }
    // However else it closes: a dialog's close does not bubble.
    document.addEventListener('close', function () {
      if (!sheetHeld || playOn.isOpen()) return;
      sheetHeld();
      sheetHeld = null;
    }, true);
    buttons.forEach(function (b) {
      b.addEventListener('click', function () { open(b); });
    });
    /* Led here from a title for a way that needs the player. */
    if (window.location.hash === '#play-on') {
      window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
      playOn.ready(function (any) {
        var shownOne = any && Array.prototype.filter.call(buttons, function (b) { return b.getClientRects().length; })[0];
        if (!shownOne || led) return;
        led = true;
        open(shownOne);
      });
    }
  }

  function inTime(promise, ms) {
    return Promise.race([promise, new Promise(function (resolve) { setTimeout(resolve, ms, null); })]);
  }

  /* Plays here, unless it plays elsewhere: a start here would end it there. Until that is known
     a press only says whether it is to play; where it is not known soon the page says so, and
     only a press for it plays it here. */
  function begin() {
    var key = String(item.rating_key);
    var playOnWay = playOn && playOn.again(key);
    var look = playOn && playOn.mayBeOnTv(root.hasAttribute('data-on-tv'));
    if (!playOnWay && !look) {
      if (!holding) startStream(position());
      return;
    }
    /* Asked again behind the message that says so, it stays until there is something to follow. */
    var mine = holding = {
      way: playOnWay ? playOnWay.way : null,
      told: !!holding,
      says: holding ? holding.says : MSG_MAYBE_TV,
      heard: false,
      at: position(),
      pressed: false,
      drop: function () {
        clearTimeout(timer);
        if (got) got.play.leave();
        got = null;
      },
    };
    var still = mine.told;
    var timer = null;
    var got = null;            // what the way has found
    if (!still) {
      swapping = true;
      setLoading(true);
    }

    function tell(text) {
      clearTimeout(timer);
      if (text) mine.says = text;
      if (mine !== holding || mine.told) return;
      mine.told = true;
      showMessage(mine.says, playAnyway);
    }

    function tellAfter(ms) {
      clearTimeout(timer);
      if (!mine.told) timer = setTimeout(tell, ms);
    }

    function endHold() {
      var told = mine.told;
      dropHold();
      if (told) hideMessage();
    }

    function startHere() {
      mine.heard = true;
      if (mine.told && (still || playOnWay)) return;
      endHold();
      startStream(position());
    }

    var found = playOnWay ? playOnWay.found : Promise.resolve(null);
    found.then(function (f) {
      got = f;
      if (f && mine !== holding) mine.drop();
    }, function () { /* said below */ });
    tellAfter(LOOK_WAIT_MS);
    (look ? playOn.onTv(key) : Promise.resolve(null)).catch(function (err) {
      if (!playOnWay) throw err;
      /* A way may still find it; that it does not says nothing of the TVs. */
      tell();
      return null;
    }).then(function (tv) {
      if (mine !== holding) return undefined;
      if (tv) {
        endHold();
        followTv(tv);
        return undefined;
      }
      if (!playOnWay) {
        startHere();
        return undefined;
      }
      tellAfter(AGAIN_WAIT_MS);
      return found.then(function (f) {
        if (mine !== holding) return;
        if (!f || !isThis(f.stream)) {
          startHere();
          return;
        }
        got = null;
        endHold();
        followAgain(playOnWay.way, f, mine.pressed ? wantPlaying : null);
      });
    }).catch(function (err) {
      mine.heard = true;
      tell(err && err.code === 'elsewhere' ? MSG_OTHER_TAB : MSG_MAYBE_TV);
    });
  }

  /* It is known, or no longer asked, where it plays; what a way has found is left to its TV. */
  function dropHold() {
    var was = holding;
    holding = null;
    if (was) was.drop();
  }

  /* From the newest place there is: where it stood on a TV a moment ago, or what the server has. */
  function playAnyway() {
    var was = holding;
    var chosen = Math.abs(position() - was.at) > 1;
    var place = was.way && was.way.release ? was.way.release(String(item.rating_key)) : null;
    if (place && place.age_s < PLACE_AGE_S) was.place = place.position_s;
    dropHold();
    if (!chosen && was.place !== undefined) pendingStart = within(was.place);
    playHere(chosen || was.place !== undefined, function () {
      holding = was;
      was.heard = true;
      showMessage(MM.reach.SILENT, playAnyway);
    });
  }

  /* `wants`: what was pressed for while it was looked for, or null. */
  function followAgain(way, found, wants) {
    var kept = found.stream.keep || {};
    hasPlayed = true;
    if (typeof found.stream.saved_s === 'number') anew = found.stream.saved_s;
    playedS = kept.played_s || 0;
    subtitle = kept.subtitle || null;
    takeMarks({ markers: kept.markers, chapters: kept.chapters });
    follow(way, found.play, found.stream, Object.assign({ quality: kept.quality }, kept.given));
    if (wants === null || wants === wantPlaying) return;
    wantPlaying = wants;
    if (wants) {
      play();
    } else {
      pausedHere = true;
      video.pause();
    }
  }

  function followTv(tv) {
    remoteStopped = false;
    away = { tv: tv };
    if (tv.play && tv.play.position_s) pendingStart = tv.play.position_s;
    swapping = false;
    setLoading(false);
    render();
    showAway();
    watchTv();
  }

  /* ---- leaving the page ----------------------------------------------- */

  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') { beaconProgress(); return; }
    if (onReturn) askRating(onReturn);
    /* The defaults may have been changed in the tab the chooser opened. */
    if (tracks) {
      askedTracks = null;
      askTracks();
    }
  });

  // A phone may not say so.
  window.addEventListener('beforeunload', function () { stepping = true; });

  window.addEventListener('pagehide', function () {
    clearTimeout(backTimer);
    backTimer = null;
    if (away && away.play && away.play.carriesOn) {
      if (video.ended) beaconStop();
      else beaconProgress();
      dropRating();
      keepRating();
      return;
    }
    var resumeAt = position();
    if (hasPlayed && countsWatched(resumeAt)) watchedHere();
    beaconStop();
    dropRating();
    keepRating();
    /* A TV's own start goes on without the page; a way's needs it. */
    if (attempt && attempt.way) dropAttempt();
    if (attempt) {
      attempt = null;
      showAway();
    }
    if (away && away.play) endAway(true);
    pendingStart = resumeAt;
    streamId = null;
    generation++;
    endLost();
    dropAim();
    if (switching) showSubtitle(item.subtitle);
    switching = false;
    destroyHls();
  });

  /* Back from the browser's page cache: the old stream was stopped. */
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted || away || (els.ask && els.ask.open)) return;
    if (holding && !holding.heard) return;
    /* Playing somewhere else it stays so. */
    if (shown(els.message) && tryAgain === playHere) return;
    wantPlaying = false;
    begin();
  });

  /* ---- start ---------------------------------------------------------- */

  startSitting();
  noteOrigin();
  setupNext();
  askNext();
  showMedia();
  buildQualityMenu();
  readVolume();
  showVolume();
  showPlayState();
  render();

  if (typeof Hls === 'undefined' || !Hls.isSupported()) {
    showMessage(MSG_UNSUPPORTED, null);
    return;
  }
  setupPlayOn();
  begin();
})();
