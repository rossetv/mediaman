/**
 * core/api.js — centralised fetch wrapper for all mediaman API calls.
 *
 * Public surface (under the global MM.api namespace):
 *
 *   MM.api.get(endpoint, options?)             → Promise<data>
 *   MM.api.post(endpoint, body?, options?)     → Promise<data>
 *   MM.api.put(endpoint, body?, options?)      → Promise<data>
 *   MM.api.patch(endpoint, body?, options?)    → Promise<data>
 *   MM.api.delete(endpoint, options?)          → Promise<data>
 *   MM.api.postForm(endpoint, params, options?) → Promise<data>
 *
 * Each method returns a Promise that resolves to the parsed JSON body.
 * If the response is not ok (HTTP >= 400), or the body contains
 * `{"ok": false}`, it rejects with an MM.api.APIError instance.
 *
 * MM.api.APIError extends Error with extra fields:
 *   .error   — machine-readable error code from the response body (string)
 *   .message — human-readable description
 *   .status  — HTTP status code (number)
 *   .issues  — optional structured per-rule failures (e.g. password-policy)
 *   .data    — full parsed JSON body so callers can read non-standard
 *              fields the server returned alongside an error
 *              (e.g. cooldown's ``next_available_at``)
 *
 * All requests include `credentials: 'same-origin'` for cookie auth.
 * Write methods (POST/PUT/PATCH/DELETE) default to
 * `Content-Type: application/json` and JSON-encode the body automatically.
 *
 * ``postForm`` builds an ``application/x-www-form-urlencoded`` body from
 * a plain object or URLSearchParams and is the right call when the
 * server endpoint reads ``Form()`` parameters rather than JSON.
 *
 * Options may include ``signal`` to wire up an AbortController for
 * cancellable requests; aborted fetches reject with the native
 * ``AbortError`` (``err.name === 'AbortError'``) so callers can detect
 * cancellation without inspecting status.
 *
 * While mediaman does not answer (core/reach.js), a read waits in silence and is
 * asked again once it does; one that takes longer than ``options.limit`` ms is let
 * go and asked once more the same way. Only once mediaman is lost does it reject, with
 * an APIError whose ``.error`` is ``'network_error'``, ``.status`` is 0 and
 * ``.message`` is one plain sentence every page can show as is; with
 * ``options.hold``, for a poll, it waits on even then. Aborts are not mapped.
 *
 * A write is never sent twice. One asked for while mediaman is known not to answer
 * is sent once it does, or rejects as above, unsent; so it does when more than two
 * minutes have passed since ``options.pressed`` (else since the call). Held writes to
 * one address go in the order asked for, each once the one before is answered, has
 * failed or has been out for 25 s. One whose
 * answer was lost rejects as above, and says that it may have gone through.
 * ``options.keepalive`` sends it at once, to outlive the page. ``options.onSend`` is
 * called as a request goes out: until then an abort leaves it unsent. A write has no
 * time limit but the caller's.
 *
 * A write refused with a 403 that says reauth_required, and that no MM.reauth.run wraps,
 * opens "Confirm it’s you" (core/reauth.js) and is sent again once confirmed; given up, it
 * rejects with an APIError whose ``.error`` is ``'reauth_cancelled'``. A read never does, and
 * neither does a call a page makes by itself, which passes ``options.ask`` false and gets the
 * refusal back.
 *
 * A 401 from an admin page sends the browser to /login (and back to the page
 * after signing in) and never settles,
 * so callers do not flash an error while the page unloads. A read the server
 * redirected to /login, /force-password-change or /make-passkey goes on to that page the
 * same way, rather than resolving with the HTML page's empty body. The public
 * keep, download and login pages, reached by emailed token or without a
 * session, and the password-change page keep their own handling.
 *
 * A page holding edits that a redirect would throw away sets
 * ``MM.api.hasUnsavedChanges = () => boolean``. While it returns true a 401
 * on a read, or such a redirect, first asks whether to leave and lose the
 * edits. A yes leaves as above, and the page's own leave guards do not ask
 * again; a no (asked once per page, then taken as given) shows an error and
 * rejects as an APIError, so the caller's error path runs and the form keeps
 * its values. A page still there a few seconds after a yes is taken as a no.
 * A write answered 401 while edits are held never leaves: it shows the error
 * and rejects, as the edits it was sending would be lost.
 *
 * A poll's timer runs ``MM.api.poll(ask)`` in place of ``ask``: an ask that
 * comes due once the page has been asked to go (beforeunload) waits, and is
 * made only if the page stays after all (the person acts on it, it is shown
 * again from the browser's cache, or it is still there a few seconds on).
 * Safari refuses a request started while the page is going and logs that as
 * an error.
 * A request a person starts is never held.
 *
 * A redirected read rejects with status 401 (to /login) or 403 (to
 * /force-password-change or /make-passkey) and ``.data.redirect`` naming the page.
 *
 * ``options.stay`` makes the call reject that way without leaving or saying
 * anything, for a caller that goes on to ``.data.redirect`` (or /login on a
 * 401) itself.
 *
 * ``MM.api.get(endpoint, {recent: true})`` takes the read of that endpoint under way, or
 * answered in the last few seconds, in place of a request of its own, for a part of a page
 * that draws what another part has just asked for. A plain read joins one asked so while it
 * is under way. A write drops them all, a connection check apart.
 *
 * Needs core/reach.js. Load this before any page-specific script
 * that calls MM.api.*.
 */
(function (global) {
  'use strict';

  global.MM = global.MM || {};

  /*
   * Fields, by role:
   *   .error    — machine-readable code (used by callers in switch statements)
   *   .message  — human-readable prose (used in toasts / inline error text)
   *   .status   — HTTP status code (helpful for 401/403/429 branching)
   *   .issues   — optional structured per-rule failures (e.g. password-policy)
   *   .data     — the full parsed response body so callers can read
   *               non-standard fields a specific endpoint returns alongside
   *               an error envelope (e.g. ``next_available_at`` on 429
   *               cooldowns). Always present on APIError; may be {} when
   *               the response had no JSON body.
   *
   * Callers should prefer .message for display and .error for branching.
   */
  function APIError(error, message, status, issues, data) {
    this.name = 'APIError';
    this.error = error || 'unknown_error';
    this.message = message || error || 'API request failed';
    this.status = status || 0;
    this.issues = issues || null;
    this.data = data || {};
    if (Error.captureStackTrace) Error.captureStackTrace(this, APIError);
  }
  APIError.prototype = Object.create(Error.prototype);
  APIError.prototype.constructor = APIError;

  /* Pages reached by emailed token (or without a session), and the pages a redirect leads
   * to, handle a 401 themselves: sending them on again would loop. */
  var PUBLIC_PATH = /^\/(keep|download|login|force-password-change|make-passkey)(\/|$)/;

  /* The only pages a redirected read is followed to. */
  var SENT_TO = {
    '/login': { error: 'session_expired', status: 401, message: 'Your session has expired.',
      go: 'Sign in',
      held: 'Your session has expired. Log in again in a new tab, then save.' },
    '/force-password-change': { error: 'password_change_required', status: 403,
      message: 'You must change your password before continuing.',
      go: 'Change password',
      held: 'You must change your password. Change it in a new tab, then save.' },
    '/make-passkey': { error: 'passkey_required', status: 403,
      message: 'You must make a passkey before continuing.',
      go: 'Make a passkey',
      held: 'You must make a passkey. Make it in a new tab, then save.' },
  };

  /* The page a read was redirected to, if it is one of ours above, else ''. */
  function redirectedTo(resp) {
    if (!resp.redirected || !resp.url) return '';
    var to;
    try { to = new URL(resp.url, window.location.href); } catch (e) { return ''; }
    if (to.origin !== window.location.origin) return '';
    return Object.prototype.hasOwnProperty.call(SENT_TO, to.pathname) ? to.pathname : '';
  }

  /* Sign-in, which says the session ended, and back to this page after it; the browser keeps
   * the hash over the redirects. A path starting // or /\ would read as another host, so it is not kept. */
  function loginUrl() {
    var here = window.location.pathname + (window.location.search || '');
    var keep = here !== '/' && /^\/(?![\/\\])/.test(here);
    return '/login?out=expired' + (keep ? '&next=' + encodeURIComponent(here) : '') +
      (window.location.hash || '');
  }

  /* ── Holding a poll while the page is going ── */

  /* A page still here this long after being sent away was kept, and its reads must not wait on. */
  var LEAVE_WAIT_MS = 5000;

  var STAY_SIGNS = ['pointerdown', 'keydown'];
  var going = null; // settles once the page has stayed

  function stays() {
    var release;
    var timer = null;
    function stayed() {
      clearTimeout(timer);
      STAY_SIGNS.forEach(function (t) { window.removeEventListener(t, stayed, true); });
      window.removeEventListener('pageshow', stayed);
      going = null;
      release();
    }
    going = new Promise(function (resolve) { release = resolve; });
    STAY_SIGNS.forEach(function (t) { window.addEventListener(t, stayed, true); });
    window.addEventListener('pageshow', stayed);
    timer = setTimeout(stayed, LEAVE_WAIT_MS);
  }

  // Only a page that polls listens, from its first poll on.
  var listening = false;
  function listen() {
    if (listening) return;
    listening = true;
    window.addEventListener('beforeunload', function () { if (!going) stays(); }, true);
  }

  /* *ask* as a poll's next ask: one that comes due while the page is going waits until it has stayed. */
  function poll(ask) {
    listen();
    return function () {
      if (going) going.then(ask);
      else ask();
    };
  }

  /* ── Waiting for mediaman ── */

  var READ_MS = 25000; // a proxy may hold a read 20 s while mediaman restarts
  var SLOW_MS = 60000;
  // These ask plex.tv or Plex, search for releases, or look up many titles, before they answer.
  var SLOW = /^\/api\/(setup\/plex\/pin\/|account\/plex(\/|$)|search\/assist\/tonight|(plex|setup)\/libraries|watch\/languages\/[^\/]+\/audio)/;
  var TRIES = 4; // of one read that gets no answer while mediaman gives others theirs
  var LATE_TRIES = 2; // of one that ran out of time: the server works on each again
  var RENEW_AFTER_MS = 5000; // a read younger than this as a silence began is not held on a dead server
  // Of this very moment, and wrong later: where a play is, a press on a remote. Never waits: the
  // player and the remote have an outage of their own.
  var MOMENT = /^\/api\/(watch\/(stream|progress)|cast|tvs)(\/|\?|$)/;

  function unanswered(message) { return new APIError('network_error', message, 0); }

  function aborted() { return Object.assign(new Error('Aborted'), { name: 'AbortError' }); }

  /* Resolves true once mediaman answers, or false once it is lost. */
  function back(options) {
    var signal = options.signal;
    return new Promise(function (resolve, reject) {
      function gaveUp() {
        cancel();
        reject(aborted());
      }
      var cancel = MM.reach.when(function (ok) {
        if (signal) signal.removeEventListener('abort', gaveUp);
        resolve(ok);
      }, options.hold, options.now);
      if (!signal) return;
      if (signal.aborted) gaveUp();
      else signal.addEventListener('abort', gaveUp);
    });
  }

  /* One request: {resp, data}, *data* null where the body is no JSON, or null for no answer. It is
   * let go after *limit* ms, if any, and resolves LATE. With *renew*, one that had waited a while
   * as a silence began is let go as it ends: a proxy may hold it on a mediaman that is gone. It
   * resolves RENEW. */
  var RENEW = {};
  var LATE = {};
  function exchange(endpoint, fetchOpts, signal, limit, renew) {
    var stop = limit ? new AbortController() : null;
    var late = false;
    var stale = false;
    var sentAt = Date.now();
    var unwait = renew ? MM.reach.when(function () {
      if (MM.reach.began() - sentAt < RENEW_AFTER_MS) return;
      stale = true;
      letGo();
    }, true) : null;
    function letGo() { stop.abort(); }
    var timer = limit ? setTimeout(function () { late = true; letGo(); }, limit) : null;
    if (stop && signal) {
      if (signal.aborted) letGo();
      else signal.addEventListener('abort', letGo);
    }
    if (stop || signal) fetchOpts.signal = stop ? stop.signal : signal;
    function over() {
      clearTimeout(timer);
      if (unwait) unwait();
      if (stop && signal) signal.removeEventListener('abort', letGo);
    }
    /* fetch, and a body cut off half way, reject with a TypeError; an abort keeps its AbortError. */
    function cut(err) {
      if (signal && signal.aborted) throw err;
      if (stale) return RENEW;
      if (late) return LATE;
      if (err && err.name === 'TypeError') return null;
      throw err;
    }
    return fetch(endpoint, fetchOpts).then(function (resp) {
      return resp.json().then(null, function (err) {
        if (late || stale || (err && (err.name === 'TypeError' || err.name === 'AbortError'))) throw err;
        return null; // no JSON, e.g. a 204 No Content
      }).then(function (data) {
        return MM.reach.none(resp.status, data) ? null : { resp: resp, data: data };
      });
    }).then(function (got) { over(); return got; }, function (err) { over(); return cut(err); });
  }

  var turns = {}; // by address: settles once the next held write to it may go
  var TURN_MS = 25000; // a write out this long holds back no other
  var HELD_MS = 120000; // a press older than this is not sent: what it was for is long past
  var KEEPALIVE_MAX = 60000; // the browser refuses more than 64 KB of a request that outlives its page
  var queued = []; // one for each held write, to send it as the page goes
  window.addEventListener('pagehide', function () {
    queued.slice().forEach(function (go) { go(); });
  });

  /* *endpoint*'s answer, waited for as the head of this file says. */
  function answerOf(endpoint, fetchOpts, options, isWrite) {
    var limit = options.limit || (isWrite ? 0 : SLOW.test(endpoint) ? SLOW_MS : READ_MS);
    var atOnce = options.keepalive || MOMENT.test(endpoint);
    var tries = 0;
    var lates = 0;
    var renewed = false;
    var out = null; // called as a held write goes out
    var goes = null; // resolves where the page goes and a held write must go now
    var pressed = options.pressed || Date.now();
    function refused() {
      return unanswered(MM.reach.words().title + (isWrite ? '. Nothing was sent.' : '. Try again in a moment.'));
    }
    function tooOld() { return unanswered('That wasn’t sent. Try again.'); }
    function send() {
      if (options.signal && options.signal.aborted) return Promise.reject(aborted());
      if (isWrite && Date.now() - pressed > HELD_MS) return Promise.reject(tooOld());
      if (options.onSend) options.onSend();
      if (out) out();
      return exchange(endpoint, Object.assign({}, fetchOpts), options.signal, limit, !isWrite && !atOnce && !renewed).then(function (got) {
        if (got === RENEW) {
          renewed = true;
          return ask();
        }
        if (got && got !== LATE) {
          MM.reach.answered();
          return got;
        }
        MM.reach.failed();
        if (isWrite) throw unanswered(MM.reach.DOUBT);
        tries += 1;
        if (got === LATE) lates += 1;
        if (atOnce || tries >= TRIES || lates >= LATE_TRIES) throw unanswered(MM.reach.SILENT);
        return ask();
      });
    }
    function ask() {
      if (!MM.reach.gap() || atOnce) return send();
      return (goes ? Promise.race([back(options), goes]) : back(options)).then(function (ok) {
        if (ok) return ask();
        throw refused();
      });
    }
    // MOMENT and keepalive writes go as they are pressed.
    if (!isWrite || atOnce || !(turns[endpoint] || MM.reach.gap())) return ask();
    var signal = options.signal;
    var before = turns[endpoint] || Promise.resolve();
    var free;
    var timer = null;
    var done = turns[endpoint] = new Promise(function (resolve) { free = resolve; });
    done.then(function () {
      clearTimeout(timer);
      if (turns[endpoint] === done) delete turns[endpoint];
    });
    var expiry = null;
    function leave() {
      clearTimeout(expiry);
      var at = queued.indexOf(go);
      if (at >= 0) queued.splice(at, 1);
    }
    out = function () {
      leave();
      timer = setTimeout(free, TURN_MS);
    };
    // As the page goes it is sent, to outlive it, though mediaman does not answer yet.
    var go;
    goes = new Promise(function (resolve) {
      go = function () {
        if (fetchOpts.body && fetchOpts.body.length > KEEPALIVE_MAX) return;
        atOnce = fetchOpts.keepalive = true;
        resolve(true);
      };
    });
    queued.push(go);
    // Mediaman's return is waited for beside the turn, so that lost or given up is told at once.
    var there = MM.reach.gap() ? back({ signal: signal, now: true }).then(function (ok) { if (!ok) throw refused(); }) : null;
    var mine = Promise.race([
      Promise.race([Promise.all([there, before]), goes]).then(ask),
      new Promise(function (_, reject) {
        if (signal) signal.addEventListener('abort', function () { reject(aborted()); });
        expiry = setTimeout(function () { reject(tooOld()); }, pressed + HELD_MS + 1 - Date.now());
      }),
    ]);
    function over() {
      leave();
      before.then(free);
    }
    mine.then(over, over);
    return mine;
  }

  /* ── One read for two who ask ── */

  var RECENT_MS = 10000;
  var KEPT = 16; // answers held at most: a long-open page reads ever new addresses
  var reads = {}; // by endpoint: {promise, shared, landed: when it was answered, or null}

  function get(endpoint, options) {
    var recent = !!options && !!options.recent;
    // A read with options of its own (a signal, stay, headers) is its caller's alone.
    if (options && Object.keys(options).some(function (k) { return k !== 'recent'; })) {
      return request('GET', endpoint, undefined, options);
    }
    var read = reads[endpoint];
    // While mediaman does not answer, a poll that comes due again joins the read that waits.
    if (read && (read.landed === null ? recent || read.shared || MM.reach.gap() : recent && Date.now() - read.landed < RECENT_MS)) {
      return read.promise;
    }
    delete reads[endpoint]; // the newest goes last
    var mine = reads[endpoint] = { promise: request('GET', endpoint), shared: recent, landed: null };
    var kept = Object.keys(reads);
    if (kept.length > KEPT) delete reads[kept[0]];
    mine.promise.then(function () { mine.landed = Date.now(); }, function () {
      if (reads[endpoint] === mine) delete reads[endpoint];
    });
    return mine.promise;
  }

  // A connection check is a POST that changes nothing a page reads.
  var CHECK = /^\/api\/settings\/test\//;

  // The addresses that take the proof are not asked for one.
  var PROOF = /^\/api\/auth\//;

  function write(method, endpoint, body, options) {
    var sent = send(method, endpoint, body, options);
    var reauth = global.MM.reauth;
    if ((options && options.ask === false) || !reauth || reauth.running() || PROOF.test(endpoint)) return sent;
    return sent.catch(function (err) {
      if (!reauth.refused(err)) throw err;
      return reauth.confirm().then(function () {
        // Confirming is a press of its own: the first one's age is not this one's.
        return send(method, endpoint, body, Object.assign({}, options, { pressed: undefined }));
      });
    });
  }

  /* What was read before or during a write may no longer be so. */
  function send(method, endpoint, body, options) {
    if (CHECK.test(endpoint)) return request(method, endpoint, body, options);
    reads = {};
    var sent = request(method, endpoint, body, options);
    function drop() { reads = {}; }
    sent.then(drop, drop);
    return sent;
  }

  function request(method, endpoint, body, options) {
    options = options || {};
    var isWrite = method !== 'GET' && method !== 'HEAD';
    var headers = {};

    /* Default Content-Type for write methods when a body is provided. */
    if (isWrite && body !== undefined && body !== null) {
      headers['Content-Type'] = 'application/json';
    }
    /* Caller-supplied headers override our defaults. */
    if (options.headers) {
      Object.keys(options.headers).forEach(function (k) {
        headers[k] = options.headers[k];
      });
    }

    var fetchOpts = {
      method: method,
      credentials: 'same-origin',
      headers: headers,
    };
    if (body !== undefined && body !== null && isWrite) {
      fetchOpts.body = typeof body === 'string' || body instanceof Blob ? body : JSON.stringify(body);
    }
    if (options.keepalive) fetchOpts.keepalive = true;

    return answerOf(endpoint, fetchOpts, options, isWrite).then(function (got) {
      var resp = got.resp;
      var status = resp.status;
      var to = isWrite ? '' : redirectedTo(resp);
      var away = to || (status === 401 ? '/login' : '');
      if (away && !options.stay && !PUBLIC_PATH.test(window.location.pathname)) {
        if (!global.MM.api.hasUnsavedChanges()) {
          window.location.href = away === '/login' ? loginUrl() : away;
          return new Promise(function () {});
        }
        /* Leaving would throw away the very edits a write was sending. */
        if (isWrite) {
          if (window.UIFeedback) window.UIFeedback.error(SENT_TO[away].held);
          return settle(got, to);
        }
        return askToLeave(away).then(function (left) {
          if (left) return new Promise(function () {});
          return settle(got, to);
        });
      }
      return settle(got, to);
    });
  }

  /* One question per page each place a redirect leads to, however many reads hit it:
   * a yes leaves, a no keeps the page, says how to go on, and stands for later reads.
   * Without the dialog, each read says how to go on, as no question is asked. */
  var asked = {};
  function askToLeave(away) {
    if (asked[away]) return asked[away];
    var sent = SENT_TO[away];
    var ui = window.UIFeedback;
    if (!ui || !ui.confirm) {
      if (ui) ui.error(sent.held);
      return Promise.resolve(false);
    }
    asked[away] = ui.confirm({
      title: sent.message,
      body: 'Leaving now loses the changes you have not saved.',
      confirmLabel: sent.go,
      confirmVariant: 'danger',
      cancelLabel: 'Stay',
      leave: true,
    }).then(function (ok) {
      return ok ? leave(away === '/login' ? loginUrl() : away) : false;
    }).then(function (left) {
      if (!left) ui.error(sent.held);
      return left;
    });
    return asked[away];
  }

  /* Goes to ``url`` and settles only if the page stays: false then. The person has agreed to
   * lose the edits, so the page's own "leave site?" guards are kept from asking again. */
  function leave(url) {
    return new Promise(function (resolve) {
      function agreed(e) { e.stopImmediatePropagation(); }
      function gone() { clearTimeout(timer); }
      // Back from the browser's page cache: the page was left, then come back to.
      function back(e) { if (e.persisted) stayed(); }
      function stayed() {
        clearTimeout(timer);
        window.removeEventListener('beforeunload', agreed, true);
        window.removeEventListener('pagehide', gone);
        window.removeEventListener('pageshow', back);
        resolve(false);
      }
      // Capture on window runs before every page guard, all added after this script.
      window.addEventListener('beforeunload', agreed, true);
      window.addEventListener('pagehide', gone);
      window.addEventListener('pageshow', back);
      var timer = setTimeout(stayed, LEAVE_WAIT_MS);
      window.location.href = url;
    });
  }

  function settle(got, to) {
    var resp = got.resp;
    var status = resp.status;
    if (to) {
      var sent = SENT_TO[to];
      throw new APIError(sent.error, sent.message, sent.status, null, { redirect: to });
    }
    var data = got.data === null ? {} : got.data;
    /* Prefer the server's human-readable .message over the machine code
     * when surfacing an error message to the user; fall back through
     * .error → resp.statusText → "HTTP <status>". The .issues array (if
     * present) is forwarded so the UI can render per-rule failures. */
    if (!resp.ok) {
      var errCode = (data && data.error) || ('http_' + status);
      var errMsg = (data && data.message) || (data && data.error) ||
                    resp.statusText || ('HTTP ' + status);
      throw new APIError(errCode, errMsg, status, data && data.issues, data);
    }
    /* Honour the `{"ok": false}` envelope this codebase uses. */
    if (data && data.ok === false) {
      var envCode = data.error || 'request_failed';
      var envMsg = data.message || data.error || 'Request failed';
      throw new APIError(envCode, envMsg, status, data.issues, data);
    }
    return data;
  }

  global.MM.api = {
    APIError: APIError,

    /* Replaced by a page whose unsaved edits a login redirect would lose. */
    hasUnsavedChanges: function () { return false; },

    loginUrl: loginUrl,

    poll: poll,

    /* The app's own message for a failure, or ``fallback``. Only a JSON body
     * that set ``message`` counts: otherwise the error holds a status line
     * or a bare code, which vary by proxy and mean nothing to a person. The
     * framework's ``detail`` counts only where the server wrote it as a
     * sentence for people: a string ending in a full stop, on a 4xx that is
     * not the framework's own (401, 403, 405); the framework's 404, "Not
     * Found", has no full stop. A lost connection, and a dialog given up, have their own. */
    messageOf: function (err, fallback) {
      if (!(err instanceof APIError)) return fallback;
      if (err.error === 'network_error') return err.message;
      if (err.error === 'reauth_cancelled') return 'Not done: confirm it’s you first.';
      var data = err.data || {};
      if (typeof data.message === 'string' && data.message) return data.message;
      var s = err.status;
      var own = s >= 400 && s < 500 && s !== 401 && s !== 403 && s !== 405;
      var detail = data.detail;
      return (own && typeof detail === 'string' && /\.$/.test(detail)) ? detail : fallback;
    },

    get: get,
    post: function (endpoint, body, options) {
      return write('POST', endpoint, body, options);
    },
    put: function (endpoint, body, options) {
      return write('PUT', endpoint, body, options);
    },
    patch: function (endpoint, body, options) {
      return write('PATCH', endpoint, body, options);
    },
    delete: function (endpoint, options) {
      return write('DELETE', endpoint, undefined, options);
    },

    /**
     * POST an ``application/x-www-form-urlencoded`` body. ``params`` may
     * be a plain object (each value coerced to a string) or an existing
     * URLSearchParams instance. Server-side, this matches FastAPI's
     * ``Form(...)`` parameters — used by the legacy ``/api/media/.../keep``
     * endpoint that predates the JSON-everywhere convention.
     */
    postForm: function (endpoint, params, options) {
      options = options || {};
      var search = (params instanceof URLSearchParams)
        ? params
        : new URLSearchParams(params || {});
      var headers = { 'Content-Type': 'application/x-www-form-urlencoded' };
      if (options.headers) {
        Object.keys(options.headers).forEach(function (k) {
          headers[k] = options.headers[k];
        });
      }
      return write('POST', endpoint, search.toString(), {
        headers: headers,
        signal: options.signal,
        ask: options.ask,
      });
    },
  };

})(window);
