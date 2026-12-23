/**
 * core/later.js — a change said with Undo and sent once its toast goes.
 *
 *   MM.later(message, {method, url, body}, undo)
 *       Says *message* with Undo, and sends once the toast goes, or at once when the page goes or
 *       its tab is hidden.
 *       Resolves with the answer, or with null where it was undone (*undo* has run by then);
 *       rejects as MM.api does. What is too big to outlive the page is sent at once, with no Undo.
 *   MM.later.flush()
 *       Sends all that waits, now: for a pane or a panel that goes away. While mediaman does not
 *       answer it sends nothing: what waits goes once it does, or at once as the page goes.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};

  var KEEPALIVE_MAX = 60000; // the browser refuses more than 64 KB of a request that outlives its page
  var pending = []; // what has not gone out: it waits for its toast to go, or for mediaman

  function request(method, url, body, how) {
    return method === 'DELETE' ? MM.api.delete(url, how) : MM.api[method.toLowerCase()](url, body, how);
  }

  function later(message, what, undo) {
    var body = what.body === undefined ? null : JSON.stringify(what.body);
    return new Promise(function (resolve, reject) {
      var item = { toast: null, send: null };
      var done = false; // past Undo
      var held = null; // aborts the request MM.api still holds
      var sent = false;
      var pressed = null;
      function forget() {
        var at = pending.indexOf(item);
        if (at >= 0) pending.splice(at, 1);
      }
      item.send = function (keepalive) {
        if (sent || (done && !held)) return; // gone, or undone
        if (held) {
          // Only the page's going is worth sending past mediaman's silence, and only what fits.
          if (!keepalive || (body && body.length > KEEPALIVE_MAX)) return;
          held.abort();
        }
        done = true;
        pressed = pressed || Date.now();
        var mine = held = new AbortController();
        function over(settle, value) {
          if (held !== mine) return;
          forget();
          settle(value);
        }
        request(what.method, what.url, body, {
          keepalive: !!keepalive,
          signal: mine.signal,
          pressed: pressed,
          onSend: function () { sent = true; forget(); }
        }).then(function (answer) { over(resolve, answer); }, function (err) { over(reject, err); });
      };
      pending.push(item);
      if (body && body.length > KEEPALIVE_MAX) {
        window.UIFeedback.success(message);
        item.send(false);
        return;
      }
      item.toast = window.UIFeedback.toast(message, {
        variant: 'success',
        action: { label: 'Undo', onClick: function () { if (done) return; done = true; forget(); undo(); resolve(null); } }
      });
      // The toast says nothing when it goes, and it goes later than its time while it is pointed at.
      var watch = new window.MutationObserver(function () {
        if (!item.toast.classList.contains('is-leaving')) return;
        watch.disconnect();
        item.send(false);
      });
      watch.observe(item.toast, { attributes: true, attributeFilter: ['class'] });
    });
  }

  function flush(leaving) {
    // Sent into a silence it would be lost, where held it goes later.
    if (leaving !== true && MM.reach.gap()) return;
    pending.slice().forEach(function (item) {
      item.send(true);
      if (item.toast) window.UIFeedback.dismiss(item.toast);
    });
  }

  window.addEventListener('pagehide', function () { flush(true); });
  // A phone may end a hidden tab with no other word, and what waited would be lost.
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') flush();
  });
  later.flush = flush;
  MM.later = later;
})();
