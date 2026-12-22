/**
 * core/later.js — a change said with Undo and sent once its toast goes.
 *
 *   MM.later(message, {method, url, body}, undo)
 *       Says *message* with Undo, and sends once the toast goes, or at once when the page goes or
 *       its tab is hidden.
 *       Resolves with the answer, or with null where it was undone (*undo* has run by then);
 *       rejects as MM.api does. What is too big to outlive the page is sent at once, with no Undo.
 *   MM.later.flush()
 *       Sends all that waits, now: for a pane or a panel that goes away.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};

  var KEEPALIVE_MAX = 60000; // the browser refuses more than 64 KB of a request that outlives its page
  var pending = []; // what waits for its toast to go

  function request(method, url, body, keepalive) {
    if (!keepalive) {
      return method === 'DELETE' ? MM.api.delete(url) : MM.api[method.toLowerCase()](url, body);
    }
    return window.fetch(url, {
      method: method,
      credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body || undefined,
      keepalive: true
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (res.ok && data.ok !== false) return data;
        throw new MM.api.APIError(data.error, data.message, res.status, null, data);
      });
    });
  }

  function later(message, what, undo) {
    var body = what.body === undefined ? null : JSON.stringify(what.body);
    return new Promise(function (resolve, reject) {
      var item = { toast: null, send: null };
      var done = false;
      function settle() {
        done = true;
        pending.splice(pending.indexOf(item), 1);
      }
      item.send = function (keepalive) {
        if (done) return;
        settle();
        request(what.method, what.url, body, keepalive).then(resolve, reject);
      };
      pending.push(item);
      if (body && body.length > KEEPALIVE_MAX) {
        window.UIFeedback.success(message);
        item.send(false);
        return;
      }
      item.toast = window.UIFeedback.toast(message, {
        variant: 'success',
        action: { label: 'Undo', onClick: function () { if (done) return; settle(); undo(); resolve(null); } }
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

  function flush() {
    pending.slice().forEach(function (item) {
      item.send(true);
      if (item.toast) window.UIFeedback.dismiss(item.toast);
    });
  }

  window.addEventListener('pagehide', flush);
  // A phone may end a hidden tab with no other word, and what waited would be lost.
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') flush();
  });
  later.flush = flush;
  MM.later = later;
})();
