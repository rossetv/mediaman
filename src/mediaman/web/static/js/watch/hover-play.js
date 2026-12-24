/* Watch page: the small player that plays a title itself, muted, from the saved place, inside a
 * card's hover. hoverPlay.start(media, { href, cls, onPlaying, onGone }) puts a video into media
 * and returns { mute, freeze, stop }. A failure or the title's end calls onGone once; freeze()
 * and stop() call nothing, and freeze() leaves the picture's frame where it is until stop().
 * hoverPlay.can() says whether this browser can play one at all.
 * It says nothing to the person, and one plays at a time.
 * hls.js is loaded here on first need, from the data-hls and data-hls-worker of the page's
 * [data-hls] element.
 * Needs core/api.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  if (!watch) return;

  var URL_BASE = '/api/watch/hover';
  var PLAY_RE = /^\/watch\/play\/([0-9]{1,18})(?:\?(.*))?$/;
  var STUCK_MS = 8000;   // without a picture that moves
  var FROZEN_MS = 1500;  // without one, before it is stepped on
  var BUFFER_S = 10;     // a hover is short, so it downloads little

  var current = null;    // the stop of the one playing
  var hlsAsked = null;   // hls.js on its way, or come

  function loadHls(from) {
    if (window.Hls) return Promise.resolve();
    if (!hlsAsked) {
      hlsAsked = new Promise(function (resolve, reject) {
        var script = document.createElement('script');
        function failed() {
          hlsAsked = null; // a later hover may fetch it again
          script.remove();
          reject(new Error('hls.js'));
        }
        script.src = from.getAttribute('data-hls');
        script.onload = function () { if (window.Hls) resolve(); else failed(); };
        script.onerror = failed;
        document.body.appendChild(script);
      });
    }
    return hlsAsked;
  }

  function newId() {
    return Array.prototype.map.call(window.crypto.getRandomValues(new Uint8Array(16)), function (b) {
      return (b < 16 ? '0' : '') + b.toString(16);
    }).join('');
  }

  function start(media, opts) {
    if (current) current();

    var done = false;
    var muted = true;
    var played = false;   // the playing event has come
    var told = false;     // onPlaying has been called
    var at = 0;           // how far the picture has got
    var id = null;        // once the server has been asked
    var ctrl = new AbortController();
    var timer = null;
    var still = null;     // the look for a frozen picture
    var steps = 0;        // steps on given to one
    var hls = null;
    var video = null;

    function freeze() {
      if (done) return;
      done = true;
      if (current === stop) current = null;
      clearTimeout(timer);
      clearTimeout(still);
      ctrl.abort();
      if (video) video.pause();
      // destroy() would blank the picture.
      if (hls) hls.stopLoad();
      // Sent though the start is unanswered: the server ends it by the id.
      if (id) window.MM.api.post(URL_BASE + '/' + id + '/stop', undefined, { keepalive: true, stay: true }).catch(function () {});
    }

    function stop() {
      freeze();
      if (hls) hls.destroy();
      if (video) {
        video.removeAttribute('src');
        video.load();
        video.remove();
      }
      hls = video = null;
    }

    function gone() {
      if (done) return;
      stop();
      if (opts.onGone) opts.onGone();
    }

    function wait() {
      clearTimeout(timer);
      timer = setTimeout(gone, STUCK_MS);
    }

    function look() {
      clearTimeout(still);
      if (steps < 2) still = setTimeout(unfreeze, FROZEN_MS);
    }

    /* WebKit can freeze what hls.js plays after its seek to the saved place (video-dev/hls.js#8177):
       it says it plays, with plenty loaded past a picture that stays still, and hls.js steps on
       only over a hole. */
    function unfreeze() {
      var b = video.buffered;
      var now = video.currentTime;
      if (!video.paused && (video.seeking || video.readyState >= 3)) {
        for (var i = 0; i < b.length; i++) {
          if (b.start(i) <= now + 1 && b.end(i) > now + 2) {
            video.currentTime = now + hls.config.nudgeOffset;
            at = video.currentTime + 0.05; // the step, or a hair past it, is not the picture moving
            steps += 1;
            break;
          }
        }
      }
      look();
    }

    function advanced() {
      if (done || !played || !(video.currentTime > at)) return;
      at = video.currentTime;
      wait();
      look();
      if (told) return;
      told = true;
      if (opts.onPlaying) opts.onPlaying();
    }

    function attach(answer) {
      var Hls = window.Hls;
      var from = document.querySelector('[data-hls]');
      if (!Hls.isSupported() || typeof answer.playlist !== 'string' || !(answer.start_s >= 0)) {
        gone();
        return;
      }
      var worker = from && from.getAttribute('data-hls-worker');
      at = answer.start_s;
      video = document.createElement('video');
      video.className = opts.cls;
      // The attribute alone does not mute a video made by script.
      video.muted = muted;
      ['muted', 'playsinline', 'disablepictureinpicture', 'disableremoteplayback'].forEach(function (name) {
        video.setAttribute(name, '');
      });
      video.setAttribute('tabindex', '-1');
      video.setAttribute('aria-hidden', 'true');
      video.addEventListener('playing', function () { played = true; });
      video.addEventListener('timeupdate', advanced);
      video.addEventListener('ended', gone);
      media.appendChild(video);
      hls = new Hls({
        /* The page's CSP allows no blob: worker, so hls.js is given its worker as a file of ours. */
        enableWorker: !!worker,
        workerPath: worker || null,
        startPosition: answer.start_s,
        maxBufferLength: BUFFER_S,
        // Without this hls.js reads minutes ahead at a low bitrate.
        maxMaxBufferLength: BUFFER_S,
        backBufferLength: BUFFER_S,
        preferManagedMediaSource: true,
      });
      // hls.js takes a 410 on a segment for passing, and asks again for many seconds.
      hls.on(Hls.Events.ERROR, function (event, data) {
        if (data.fatal || (data.response && data.response.code === 410)) gone();
      });
      hls.on(Hls.Events.MANIFEST_PARSED, function () {
        if (done) return;
        var playing = video.play();
        if (playing) playing.catch(gone);
        look();
      });
      hls.loadSource(answer.playlist);
      hls.attachMedia(video);
    }

    function begin() {
      var match = PLAY_RE.exec(opts.href);
      if (!match) {
        // Not before the caller has what start() returns.
        timer = setTimeout(gone, 0);
        return;
      }
      var from = document.querySelector('[data-hls]');
      id = newId();
      wait();
      var asked = window.MM.api.post(URL_BASE, {
        id: id,
        rating_key: match[1],
        resume: /(?:^|&)resume=1(?:&|$)/.test(match[2] || ''),
      }, { signal: ctrl.signal, stay: true });
      var loaded = window.Hls || from ? loadHls(from) : Promise.reject(new Error('no hls.js'));
      Promise.all([asked, loaded]).then(function (got) {
        if (!done) attach(got[0]);
      }).catch(gone);
    }

    current = stop;
    begin();

    return {
      mute: function (on) {
        muted = !!on;
        if (video) video.muted = muted;
      },
      freeze: freeze,
      stop: stop,
    };
  }

  /* Whether one can play here: hls.js says once it has come, until then what it needs. */
  function can() {
    return window.Hls ? window.Hls.isSupported() : !!(window.ManagedMediaSource || window.MediaSource || window.WebKitMediaSource);
  }

  watch.hoverPlay = { start: start, can: can };
})();
