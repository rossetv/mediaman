/* UI feedback helpers: styled replacements for alert() / confirm().
 *
 *   window.UIFeedback.confirm({
 *     title: 'Remove all keeps?',
 *     body:  'Seasons may be scheduled for deletion on the next scan.',
 *     confirmLabel: 'Remove all',        // default: 'Confirm'
 *     confirmVariant: 'danger',           // 'danger' | 'primary' (default)
 *     cancelLabel: 'Cancel',              // default: 'Cancel'
 *     leave: true,                        // a yes leaves the page: the dialog goes slower,
 *                                         // behind its pressed button (data-leave)
 *   }) → Promise<boolean>
 *
 *   window.UIFeedback.dismissConfirm()   any that is open answers false; true where one was
 *
 *   window.UIFeedback.toast('Saved', { variant: 'success' })
 *                          ^ string text; variant: 'success' | 'error' | 'info' (default)
 *                          auto-dismisses after 4s, or by its length up to 20s;
 *                          a click on it takes it away, and an error stays while
 *                          the pointer is on it.
 *
 *   window.UIFeedback.toast('Removed', {
 *     action: { label: 'Undo', onClick: function () { ... } }
 *   })
 *                          adds a button to the toast; clicking it runs onClick
 *                          and dismisses the toast. A toast with an action stays
 *                          8s unless `duration` says otherwise, and is not
 *                          dismissed while the button has keyboard focus, nor
 *                          while it is marked `data-offline`. The
 *                          label 'Undo' marks an undo: Ctrl+Z presses its button.
 *                          With `dialog`, the aria-modal it came from, it does
 *                          while that one is open too.
 *
 *   window.UIFeedback.toast('Spending is near the limit', {
 *     action: { label: 'View', onClick: function () { ... } },
 *     close: function () { ... }
 *   })
 *                          with `close`, a dismiss button too, which runs it; the toast
 *                          stays until one of its buttons is pressed, and is never
 *                          dropped to make room.
 *
 *   window.UIFeedback.dismiss(node)   takes away a toast, as toast() returned it
 *
 *   window.UIFeedback.hold(true)      hides the toasts, whose time stops; hold(false)
 *                                     shows them again, each with its full time
 *
 *   window.UIFeedback.error(message)  — shorthand for toast(msg, { variant: 'error' })
 *
 * Requires: core/dom.js (MM.dom.holdPage and placed), for confirm().
 */
(function (global) {
  'use strict';

  var el = global.MM.dom.el;

  // Remove `node` once its exit transition ends; the timeout covers a
  // transition that never runs (hidden tab, no change in computed style).
  function removeAfterExit(node) {
    var done = false;
    function remove() {
      if (done) return;
      done = true;
      node.removeEventListener('transitionend', onEnd);
      if (node.parentNode) node.parentNode.removeChild(node);
    }
    function onEnd(e) { if (e.target === node && e.propertyName === 'opacity') remove(); }
    node.addEventListener('transitionend', onEnd);
    setTimeout(remove, exitMs(node) + 100);
  }

  // The longest transition (delay included) the node runs, in ms.
  function exitMs(node) {
    var cs = getComputedStyle(node);
    function list(v) {
      return v.split(',').map(function (t) {
        var n = parseFloat(t) || 0;
        return /ms\s*$/.test(t) ? n : n * 1000;
      });
    }
    var d = list(cs.transitionDuration), dl = list(cs.transitionDelay), max = 0;
    d.forEach(function (x, i) { max = Math.max(max, x + dl[i % dl.length]); });
    return max;
  }

  var seen = new WeakMap();   // each toast's box as it was before a change
  var slides = new WeakMap(); // the slide each toast is running
  var sliding = false;

  // Runs *change* to the stack and slides every toast that stayed from where it
  // was to where it now is, instead of letting it jump. Under reduced motion
  // the stack just changes.
  function slide(change) {
    var host = document.getElementById('ui-toast-host');
    if (sliding || !host) { change(); return; }
    var kids = Array.prototype.slice.call(host.children);
    kids.forEach(function (c) {
      seen.set(c, c.getBoundingClientRect());
      if (slides.has(c)) slides.get(c).cancel();
    });
    var fading = kids.filter(function (c) { return c.classList.contains('is-leaving'); });
    var was = host.getBoundingClientRect();
    sliding = true;
    try { change(); } finally { sliding = false; }
    // One already fading is pinned in the host, which grows and shrinks with the stack: it is moved
    // back by as much, so it stays where it stood. By the host's move, not its own box, which its
    // fade's transform shifts.
    var now = host.getBoundingClientRect();
    fading.forEach(function (c) {
      c.style.top = (parseFloat(c.style.top) + was.top - now.top) + 'px';
      c.style.left = (parseFloat(c.style.left) + was.left - now.left) + 'px';
    });
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    kids.forEach(function (c) {
      if (!c.parentNode || !c.animate || c.classList.contains('is-leaving')) return;
      var dy = seen.get(c).top - c.getBoundingClientRect().top;
      if (Math.abs(dy) < 1) return;
      // `translate`, not `transform`: the toast's own fade-in owns transform.
      var ease = getComputedStyle(document.documentElement).getPropertyValue('--ease-out').trim();
      slides.set(c, c.animate({ translate: ['0 ' + dy + 'px', '0 0'] }, { duration: 180, easing: ease || 'ease-out' }));
    });
  }

  // A leaving toast fades where it is, out of the flow, so it holds no slot.
  function pin(node) {
    var r = seen.get(node) || node.getBoundingClientRect();
    node.style.position = 'absolute';
    node.style.margin = '0';
    node.style.width = r.width + 'px';
    var h = node.parentNode.getBoundingClientRect();
    node.style.top = (r.top - h.top) + 'px';
    node.style.left = (r.left - h.left) + 'px';
  }

  function dismissToast(node) {
    if (node.classList.contains('is-leaving')) return;
    slide(function () {
      node.classList.add('is-leaving');
      node.classList.remove('is-visible');
      if (node.parentNode) pin(node);
    });
    removeAfterExit(node);
    tellShortcut();
  }

  // What is full screen hides all that is outside it. A video shows no child.
  function toastHome() {
    var full = document.fullscreenElement || document.webkitFullscreenElement;
    return full && full.tagName !== 'VIDEO' ? full : document.body;
  }

  function ensureToastHost() {
    var host = document.getElementById('ui-toast-host');
    if (!host) {
      host = el('div', 'ui-toast-host', null, { id: 'ui-toast-host', role: 'status', 'aria-live': 'polite' });
      toastHome().appendChild(host);
      ['fullscreenchange', 'webkitfullscreenchange'].forEach(function (name) {
        document.addEventListener(name, rehome);
      });
    }
    return host;
  }

  function rehome() {
    var host = document.getElementById('ui-toast-host');
    var active = document.activeElement;
    if (host.parentNode === toastHome()) return;
    toastHome().appendChild(host);
    if (active && host.contains(active)) active.focus();
  }

  var raisedFrom = new WeakMap(); // the dialog an action toast came from, by its button
  var undoListening = false;
  var undoHint = /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent || '') ? 'Cmd+Z' : 'Ctrl+Z';

  // A confirm dialog or any open aria-modal dialog owns the keyboard.
  // Not *own*, the dialog a toast came from.
  function modalOpen(own) {
    if (document.querySelector('.ui-confirm-overlay:not(.is-leaving)')) return true;
    return Array.prototype.some.call(document.querySelectorAll('[aria-modal="true"]'), function (m) {
      if (m === own || m.getAttribute('aria-hidden') === 'true') return false;
      // No box: it, or something it stands in, is not shown.
      return m.getClientRects().length > 0 && getComputedStyle(m).visibility !== 'hidden';
    });
  }
  function newestUndo() {
    var btns = document.querySelectorAll('.ui-toast--undo:not(.is-leaving) .ui-toast__action');
    return btns[btns.length - 1];
  }
  // Only the newest Undo answers the shortcut, so only its button is told with it.
  function tellShortcut() {
    var newest = newestUndo();
    Array.prototype.forEach.call(document.querySelectorAll('.ui-toast--undo .ui-toast__action'), function (b) {
      if (b === newest) b.setAttribute('aria-keyshortcuts', 'Control+Z Meta+Z');
      else b.removeAttribute('aria-keyshortcuts');
      b.setAttribute('aria-label', b.textContent + (b === newest ? ' (' + undoHint + ')' : ''));
    });
  }
  // Ctrl/Cmd+Z presses the newest Undo, except in a text
  // field where it is the field's own undo.
  function listenForUndo() {
    if (undoListening) return;
    undoListening = true;
    document.addEventListener('keydown', function (e) {
      if (!e.key || e.key.toLowerCase() !== 'z' || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return;
      var t = e.target;
      if (t && (t.isContentEditable || /^(input|textarea|select)$/i.test(t.tagName))) return;
      var last = newestUndo();
      if (!last || modalOpen(raisedFrom.get(last))) return;
      e.preventDefault();
      last.click();
    });
  }

  // A refusal that ends "Try again in 48 seconds." is the same refusal a second later.
  function sameSaying(a, b, variant) {
    if (a === b) return true;
    if (variant !== 'error' || typeof a !== 'string' || typeof b !== 'string') return false;
    var count = /\d+( (?:second|minute|hour)s?\.)$/;
    return a.replace(count, '#$1') === b.replace(count, '#$1');
  }

  // How long a message stays: *least*, or as long as it takes to read, up to 20s.
  function readingTime(message, least) {
    return Math.max(least, Math.min(20000, String(message).length * 70));
  }

  function toast(message, opts) {
    opts = opts || {};
    var variant = opts.variant || 'info';
    var host = ensureToastHost();
    var action = opts.action;
    // The same plain message already up is shown again from its full time, not stacked twice.
    if (!(action && action.label) && !opts.close) {
      var twin = Array.prototype.filter.call(host.children, function (c) {
        return !c.classList.contains('is-leaving') && !c.classList.contains('ui-toast--action') &&
          c.classList.contains('ui-toast--' + variant) && sameSaying(said.get(c), message, variant);
      })[0];
      if (twin && restarts.has(twin)) {
        twin.classList.toggle('ui-toast--stay', !!opts.stay);
        restarts.get(twin)(readingTime(message, opts.duration || 4000));
        said.set(twin, message);
        if (variant === 'error') {
          // Emptied for a frame so a screen reader hears the same words again.
          twin.textContent = '';
          requestAnimationFrame(function () { twin.textContent = message; });
        }
        return twin;
      }
    }
    var node = el('div', 'ui-toast ui-toast--' + variant, null, { role: variant === 'error' ? 'alert' : 'status' });
    // One that stays is never dropped to make room: it says what is still true.
    if (opts.stay || opts.close) node.classList.add('ui-toast--stay');
    said.set(node, message);
    var close = typeof opts.close === 'function' ? opts.close : null;
    if (!(action && action.label && typeof action.onClick === 'function')) action = null;
    if (action || close) node.appendChild(el('span', 'ui-toast__msg', message));
    else {
      node.textContent = message;
      node.addEventListener('click', function () {
        // Not a click that ends picking out its words.
        if (!String(global.getSelection ? global.getSelection() : '')) dismissToast(node);
      });
    }
    var cameFrom = null; // where the focus was before it came to one of the buttons
    node.addEventListener('focusin', function (e) {
      if (e.relatedTarget && !node.contains(e.relatedTarget)) cameFrom = e.relatedTarget;
    });
    function giveBack() {
      if (cameFrom && cameFrom.isConnected && node.contains(document.activeElement)) cameFrom.focus({ preventScroll: true });
    }
    if (action) {
      node.classList.add('ui-toast--action');
      var btn = el('button', 'ui-toast__action', action.label, { type: 'button' });
      if (opts.dialog) raisedFrom.set(btn, opts.dialog);
      btn.addEventListener('click', function () {
        if (node.classList.contains('is-leaving')) return;
        giveBack();
        dismissToast(node);
        action.onClick();
      });
      node.appendChild(btn);
    }
    if (close) {
      node.classList.add('ui-toast--closable');
      var shut = el('button', 'ui-toast__close', null, { type: 'button', 'aria-label': 'Dismiss' });
      shut.appendChild(global.MM.dom.icon('i-xmark'));
      shut.addEventListener('click', function () {
        if (node.classList.contains('is-leaving')) return;
        giveBack();
        dismissToast(node);
        close();
      });
      node.appendChild(shut);
    }
    if (action && action.label === 'Undo') {
      node.classList.add('ui-toast--undo');
      listenForUndo();
    }
    // At most three at once, two on a phone, and never a stack taller than the
    // host's height budget. Plain toasts go first, then older errors, and only
    // then the oldest Undo. A new Undo or error always stays; a plain one with
    // no plain toast before it gives way itself rather than an Undo. On a phone
    // the newest error on screen is kept.
    var phone = window.matchMedia('(max-width: 600px), (max-height: 420px)').matches;
    var most = phone ? 2 : 3;
    var live = function () {
      return Array.prototype.filter.call(host.children, function (c) {
        return !c.classList.contains('is-leaving');
      });
    };
    // Leaving toasts are out of the flow, so only the live ones take room.
    var overBudget = function () {
      var cs = getComputedStyle(host);
      var toasts = live();
      var used = toasts.reduce(function (sum, c) { return sum + c.offsetHeight; }, 0);
      return used + (toasts.length - 1) * (parseFloat(cs.rowGap) || 0) > parseFloat(cs.maxHeight);
    };
    var others = function () {
      return live().filter(function (c) { return c !== node && !c.classList.contains('ui-toast--stay'); });
    };
    var is = function (c, cls) { return c.classList.contains(cls); };
    slide(function () {
      host.appendChild(node);
      tellShortcut();
      var kids = others();
      while (kids.length > 0 && (live().length > most || overBudget())) {
        var crowded = live().length > most;
        var unfocused = function (c) { return !c.contains(document.activeElement); };
        // On a phone the newest error on screen is kept, so it is never lost unseen.
        var errors = kids.filter(function (c) { return is(c, 'ui-toast--error'); });
        var kept = phone && crowded && !is(node, 'ui-toast--error') ? errors[errors.length - 1] : null;
        var spare = kids.filter(function (c) { return c !== kept; });
        var victim =
          spare.filter(function (c) { return !is(c, 'ui-toast--error') && !is(c, 'ui-toast--action'); })[0] ||
          spare.filter(function (c) { return is(c, 'ui-toast--error'); })[0] ||
          (crowded && !is(node, 'ui-toast--error') && !is(node, 'ui-toast--action') && !is(node, 'ui-toast--stay') && node) ||
          (crowded && spare.filter(unfocused)[0]);
        if (!victim) break;
        dismissToast(victim);
        kids = others();
      }
    });
    // Animate in on next frame
    requestAnimationFrame(function () { node.classList.add('is-visible'); });
    var duration = readingTime(message, opts.duration || (action ? 8000 : 4000));
    var runs = 0; // only the newest wait expires it
    var timer = null;
    function run(ms) {
      var mine = ++runs;
      if (timer !== null) clearTimeout(timer);
      timer = null;
      if (!held) timer = setTimeout(function () { timer = null; if (mine === runs) expire(); }, ms);
    }
    if (!close) restarts.set(node, function (ms) { if (ms) duration = ms; run(duration); });
    var rested = false;
    function expire() {
      // One taken away keeps its data-offline for good, so it must not wait on it.
      if (held || node.classList.contains('is-leaving')) return;
      // An action out of use while mediaman is away (panel/offline.js) waits for it, then has its
      // full time again.
      if (action && btn.hasAttribute('data-offline')) {
        rested = true;
        run(2000);
        return;
      }
      if (rested) {
        rested = false;
        run(duration);
        return;
      }
      // Never take the button away from someone about to press it, nor an
      // error from under the pointer of someone reading it. A touch screen's
      // sticky :hover after a tap does not count as a pointer.
      var pointerHover = window.matchMedia('(hover: hover)').matches && node.matches(':hover');
      if ((action && node.contains(document.activeElement)) || ((action || variant === 'error') && pointerHover)) {
        run(2000);
        return;
      }
      dismissToast(node);
    }
    // One with its own dismiss waits for it.
    if (!close) run(duration);
    return node;
  }

  var held = false;
  var said = new WeakMap(); // each toast's message, kept where its text is emptied for a frame
  var restarts = new WeakMap(); // each toast's timer, started again with its full time

  function hold(on) {
    if (!!on === held) return;
    held = !!on;
    var host = document.getElementById('ui-toast-host');
    if (!host) return;
    host.style.visibility = held ? 'hidden' : '';
    Array.prototype.forEach.call(host.children, function (c) {
      var restart = restarts.get(c);
      if (restart && !c.classList.contains('is-leaving')) restart();
    });
  }

  var asked = 0;
  var open = []; // what answers each open confirm with no, the newest last

  function confirmDialog(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var id = 'ui-confirm-' + (++asked);
      var titleId = id + '-title';
      var bodyId = id + '-body';
      var overlay = el('div', 'ui-confirm-overlay', null, { role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId });
      var card = el('div', 'ui-confirm-card');
      var h = el('h3', 'ui-confirm-title', opts.title || 'Are you sure?', { id: titleId });
      var p = el('p', 'ui-confirm-body', null, { id: bodyId });
      if (opts.body) {
        p.textContent = opts.body;
        overlay.setAttribute('aria-describedby', bodyId);
      }
      var actions = el('div', 'ui-confirm-actions');
      var cancelBtn = el('button', 'btn btn--ghost', opts.cancelLabel || 'Cancel', { type: 'button' });
      var confirmClass = 'btn ' + (opts.confirmVariant === 'danger' ? 'btn--danger' : 'btn--accent-soft');
      var confirmBtn = el('button', confirmClass, opts.confirmLabel || 'Confirm', { type: 'button' });
      actions.appendChild(cancelBtn);
      actions.appendChild(confirmBtn);
      card.appendChild(h);
      if (opts.body) card.appendChild(p);
      card.appendChild(actions);
      overlay.appendChild(card);
      var letGo = window.MM.dom.holdPage();
      toastHome().appendChild(overlay);

      var closed = false;
      function cleanup(result) {
        if (closed) return;
        closed = true;
        open.splice(open.indexOf(cancel), 1);
        // Set before it closes, so the exit timing read below is the slower one.
        if (result && opts.leave) overlay.setAttribute('data-leave', '');
        overlay.classList.add('is-leaving');
        window.ModalA11y.onClosed(id);
        // The caller gets its answer once the history is in line; the dialog fades out behind it.
        release(function () { resolve(result); });
        overlay.classList.remove('is-visible');
        letGo();
        removeAfterExit(overlay);
      }
      function cancel() { cleanup(false); }
      overlay.id = id;
      open.push(cancel);
      var release = onBack(cancel);
      // The rest of a double tap on what asked lands on the dialog: it answers nothing.
      window.MM.dom.placed(overlay, 'question');
      cancelBtn.addEventListener('click', cancel);
      confirmBtn.addEventListener('click', function () { cleanup(true); });
      overlay.addEventListener('click', function (e) { if (e.target === overlay) cancel(); });

      window.ModalA11y.register(id, cancel);
      window.ModalA11y.onOpened(id);
      // Animate in
      requestAnimationFrame(function () { overlay.classList.add('is-visible'); });
    });
  }

  /* ── Back ── */

  // Each thing that lies over a page holds a history entry, so that Back takes the top one only.
  var layers = [];     // what Back closes, the top one last
  var entries = 0;     // the history entries added for them
  var base = 0;        // the depth of the page's own entry under them
  var stepping = null; // while a step back of our own is under way: the address to keep
  var lateStep = null;
  var hearing = false; // a popstate of someone else's is being taken: no entry is added by it
  var settled = [];    // run once the history is in line

  function here() { var s = global.history.state; return (s && s.mmBack) || 0; }

  function follow() {
    if (stepping !== null) return;
    if (layers.length < entries) {
      var over = here() - base - layers.length;
      entries = layers.length;
      // None where the page has since gone on to an entry of its own.
      if (over > 0) {
        stepping = global.location.href;
        lateStep = setTimeout(stepped, 1000); // a browser that never answers
        global.history.go(-over);
        return;
      }
    }
    if (!entries) base = here();
    while (entries < layers.length) {
      var at = global.location.pathname + global.location.search + global.location.hash;
      global.history.pushState(Object.assign({}, global.history.state, { mmBack: base + ++entries }), '', at);
    }
    settled.splice(0).forEach(function (fn) { fn(); });
  }

  function stepped() {
    clearTimeout(lateStep);
    var href = stepping;
    stepping = null;
    // The entry gone back to may name what has since been replaced, as the episode before.
    if (href !== global.location.href) global.history.replaceState(global.history.state, '', href);
    follow();
  }

  /* Back calls *close* while this is the top. The function returned gives the entry up once it has
     closed another way, and runs *done* when the history is back in line: navigate from there. */
  function onBack(close) {
    var history = global.history;
    if (!history || !history.pushState || !global.addEventListener || hearing) {
      return function (done) { if (done) done(); };
    }
    var layer = { close: close };
    layers.push(layer);
    follow();
    return function (done) {
      var at = layers.indexOf(layer);
      if (at >= 0) layers.splice(at, 1);
      if (done) settled.push(done);
      // Once what takes its place has said so.
      setTimeout(follow, 0);
    };
  }

  // Ahead of the page's own listeners: under what is closed nothing changed, and they hear nothing.
  if (global.addEventListener) {
    global.addEventListener('popstate', function (e) {
      if (stepping !== null) {
        e.stopImmediatePropagation();
        stepped();
        return;
      }
      var left = entries ? Math.max(0, here() - base) : 0;
      if (left >= entries) {
        hearing = true;
        setTimeout(function () { hearing = false; }, 0);
        return;
      }
      e.stopImmediatePropagation();
      entries = left;
      while (layers.length > left) layers.pop().close();
      follow();
    }, true);
  }

  global.UIFeedback = {
    onBack: onBack,
    confirm: confirmDialog,
    dismissConfirm: function () {
      var was = open.length > 0;
      while (open.length) open[open.length - 1]();
      return was;
    },
    toast: toast,
    dismiss: dismissToast,
    hold: hold,
    error: function (msg) { return toast(msg, { variant: 'error' }); },
    success: function (msg) { return toast(msg, { variant: 'success' }); }
  };
})(window);
