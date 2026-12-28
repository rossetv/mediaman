/* The sheet of a title's page: a glass box by what opened it, or up from the foot of a phone, whose
 * views push and pop. On MM.title.sheet:
 *
 *   show(view, opener)   opens it on *view*, by *opener*, which has the focus back once it closes
 *   push(view)           a step deeper; what opened it carries data-opens="<the view's id>" and has
 *                        the focus back on the way out
 *   pop()                a step back, from the first one out
 *   close()
 *   deep(views, back)    what is over the page, the sheet or what it opens in its own place, is
 *                        that many views deep, 0 once closed; back() steps one out. Called from
 *                        the press that goes deeper
 *   render()             draws the view on show again, as below
 *   top()                the view on show, or null
 *   redraw(node, draw)   draws *node* again, by draw(fresh node): only what differs is replaced, and
 *                        the focus stays on the control with the same data-k. So a press reads what
 *                        is so as it is pressed, never what was so as it was drawn. Where what had
 *                        it, or was to have it back from a confirm, is drawn away, a title takes it
 *
 * A view: {id, title(), draw(node), wide, closed()}, wide being its width in px and closed, which it
 * may have, called once it is gone. The focus goes to its title, or to what it marks with
 * data-modal-focus. A *quiet* view's title is for screen readers alone and it has no Close button:
 * on a phone its head is left as a handle. A view with paint(node) draws over its pane in place, so
 * that its scroll and a field's focus stay, in draw's stead.
 *
 * It is no <dialog>: a confirm, the password prompt and the toasts have to come over it.
 *
 * Requires: core/dom.js, modal-a11y.js, watch/core.js.
 */
(function (global) {
  'use strict';

  var MM = global.MM;
  var T = MM.title = MM.title || {};
  var el = MM.dom.el;
  var ID = 'title-sheet';
  var TURN_MS = 260;
  var LEAVE_MS = 400;  // the most a sheet takes to go, should its animation never say it ended
  var DRAG_AWAY = 90;  // px down that let go of the sheet

  var root = null;     // while open: the layer over the page, {box, head, views, pane} on it
  var parts = null;
  var stack = [];
  var opener = null;

  /* Back steps out of what is over the page, a view at a time: each view has an entry of the
     history, the page's own over again. An entry is added only as a person presses into a view,
     never as Back is taken: Chromium's Back button passes over one added with no press. */
  var want = 0;          // the views over the page
  var held = 0;          // the entries added for them
  var base = 0;          // the depth of the page's own entry under them
  var out = null;        // steps one view out
  var stepping = false;  // a step through the history is asked for and not yet made
  var popping = false;   // Back is being taken

  function here() { return (global.history.state && global.history.state.mmSheet) || 0; }
  function step(by) { stepping = true; global.history.go(by); }

  function deep(views, back) {
    want = views;
    if (views) out = back;
    // Once what takes another's place has said how deep it is.
    if (views < held) setTimeout(trim, 0);
    if (views <= held || stepping || popping) return;
    if (!held) base = here();
    while (held < views) {
      global.history.pushState(Object.assign({}, global.history.state, { mmSheet: base + ++held }), '');
    }
  }

  /* What closed by another way than Back gives back the entries it has left. */
  function trim() {
    if (stepping || want >= held) return;
    var over = here() - base - want;
    held = want;
    // None where the page has since gone on to an entry of its own.
    if (over > 0) step(-over);
  }

  global.addEventListener('popstate', function () {
    if (stepping) { stepping = false; return; }
    var left = Math.max(0, here() - base);
    if (!held || left >= held) return;
    // Back with a question open takes the question away, and only that: forward to the entry again.
    if (global.UIFeedback && global.UIFeedback.dismissConfirm && global.UIFeedback.dismissConfirm()) {
      step(held - left);
      return;
    }
    held = left;
    popping = true;
    for (var was = -1; want > held && want !== was;) {
      was = want;
      out();
    }
    popping = false;
  });

  // Loaded again with the sheet open, the page stands on an entry whose view is gone: back to its own.
  global.addEventListener('load', function () {
    setTimeout(function () { if (!held && here()) step(-here()); }, 0);
  }, { once: true });

  function phone() { return global.matchMedia('(max-width: 699.98px)').matches; }
  function calm() { return global.MMWatch.core.reduceMotion(); }
  function top() { return stack[stack.length - 1]; }

  function redraw(node, draw) {
    var fresh = document.createElement(node.tagName);
    draw(fresh);
    var active = document.activeElement;
    var had = node.contains(active) && active !== node;
    var owed = []; // what in here a confirm opened from it gives the focus back to
    global.ModalA11y.handOn(function (was) { if (node.contains(was)) owed.push(was); return null; });
    var kids = Array.prototype.slice.call(fresh.childNodes);
    kids.forEach(function (kid, i) {
      var old = node.childNodes[i];
      if (!old) node.appendChild(kid);
      else if (!old.isEqualNode(kid)) old.replaceWith(kid);
    });
    Array.prototype.slice.call(node.childNodes, kids.length).forEach(function (n) { n.remove(); });
    function gone(was) { return !document.documentElement.contains(was); }
    function again(was) {
      var key = gone(was) && was.getAttribute('data-k');
      return key ? MM.dom.findByAttr(node, 'data-k', key) : null;
    }
    /* The sheet's title, or the page's for what stands on the page. */
    function heading() { return parts && parts.box.contains(node) ? title() : document.getElementById('ttl-title'); }
    global.ModalA11y.handOn(function (was) { return again(was) || (owed.indexOf(was) >= 0 && gone(was) ? heading() : null); });
    if (opener) opener = again(opener) || opener;
    if (!had || node.contains(active)) return;
    var to = again(active) || node.querySelector('button') || heading();
    if (to) to.focus({ preventScroll: true });
  }

  function title() { return parts.head.querySelector('.tl-sheet__name'); }

  function headButton(cls, icon, label, press) {
    var b = el('button', cls, MM.dom.icon(icon), { type: 'button', 'aria-label': label, 'data-k': label });
    b.addEventListener('click', function () { press(); });
    return b;
  }

  function render() {
    if (!root) return;
    var view = top();
    parts.box.style.setProperty('--sheet-w', (view.wide || 372) + 'px');
    parts.box.classList.toggle('tl-sheet--quiet', !!view.quiet);
    if (view.paint) view.paint(parts.pane);
    else redraw(parts.pane, view.draw);
    redraw(parts.head, function (node) {
      if (stack.length > 1) node.appendChild(headButton('play-on__back', 'i-chevron-left', 'Back to ' + stack[stack.length - 2].title(), pop));
      node.appendChild(el('span', view.quiet ? 'tl-sheet__name sr-only' : 'tl-sheet__name', view.title(), {
        id: ID + '-name', tabindex: '-1', 'data-modal-focus': parts.pane.querySelector('[data-modal-focus]') ? null : ''
      }));
      if (!view.quiet) node.appendChild(headButton('', 'i-xmark', 'Close', close));
    });
  }

  function pane() { return el('div', 'tl-view'); }

  function focusIn() {
    (parts.pane.querySelector('[data-modal-focus]') || title()).focus({ preventScroll: true });
  }

  function show(view, from) {
    // A press in the instant the history steps back would get no entry of its own.
    if (stepping) return;
    if (root) close(true);
    global.MMWatch.core.clearErrors();
    opener = from || document.activeElement;
    // As Safari does not on a press: it is who has the focus back.
    if (opener && opener !== document.activeElement) opener.focus({ preventScroll: true });
    stack = [view];
    root = el('div', 'tl-over', null, { id: ID, role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': ID + '-name' });
    parts = { box: el('div', 'play-on tl-sheet'), head: el('div', 'play-on__head'), views: el('div', 'tl-views'), pane: pane() };
    parts.views.appendChild(parts.pane);
    parts.box.appendChild(parts.head);
    parts.box.appendChild(parts.views);
    root.appendChild(parts.box);
    document.body.appendChild(root);
    MM.dom.placed(root);
    document.documentElement.classList.add('has-lang-sheet'); // the toasts of a phone stand clear of it
    var outside = false; // a press that began in the sheet and slid out does not close it
    root.addEventListener('pointerdown', function (e) { outside = e.target === e.currentTarget; });
    root.addEventListener('click', function (e) { if (outside && e.target === e.currentTarget) close(); });
    drag(parts.box);
    render();
    place();
    global.ModalA11y.register(ID, pop); // Escape
    global.ModalA11y.onOpened(ID);
    deep(1, pop);
  }

  /* Under what opened it, or over it where there is more room; it grows away from it. */
  function place() {
    var box = parts.box;
    var at = box.style;
    ['top', 'bottom', 'left', '--sheet-max'].forEach(function (name) { at.removeProperty(name); });
    if (phone()) return;
    var by = opener && opener.getClientRects().length ? opener.getBoundingClientRect()
      : { left: innerWidth / 2, width: 0, right: innerWidth / 2, top: 120, bottom: 120 };
    var width = Math.min(top().wide || 372, innerWidth - 24);
    var middle = by.left + by.width / 2;
    var left = Math.max(12, Math.min(innerWidth - width - 12, middle > innerWidth / 2 ? by.right - width : by.left));
    var under = innerHeight - by.bottom - 20;
    var over = by.top - 20;
    var up = under < 380 && over > under;
    var room = up ? over : under;
    at.left = left + 'px';
    if (room < 260) {
      at.top = '12px';
      at.setProperty('--sheet-max', innerHeight - 24 + 'px');
    } else {
      at[up ? 'bottom' : 'top'] = (up ? innerHeight - by.top : by.bottom) + 8 + 'px';
      at.setProperty('--sheet-max', Math.min(640, room) + 'px');
    }
    at.setProperty('--ox', middle - left + 'px');
    at.setProperty('--oy', room < 260 ? '50%' : up ? '100%' : '0');
  }

  /* The view on show in, the last one out: *way* 1 is deeper, -1 back. */
  function turn(way) {
    var old = parts.pane;
    var mine = parts;
    var from = mine.views.offsetHeight;
    var cur = mine.pane = pane();
    mine.views.appendChild(cur);
    old.inert = true;
    MM.dom.placed(mine.box);
    render();
    place();
    if (calm()) { old.remove(); return; }
    old.classList.add(way > 0 ? 'is-out-left' : 'is-out-right');
    cur.classList.add(way > 0 ? 'is-in-right' : 'is-in-left');
    var to = cur.offsetHeight;
    mine.views.style.height = from + 'px';
    void mine.views.offsetHeight;
    mine.box.classList.add('is-turning');
    mine.views.style.height = to + 'px';
    setTimeout(function () {
      old.remove();
      cur.classList.remove('is-in-right', 'is-in-left');
      if (mine.pane !== cur) return;
      mine.views.style.height = '';
      mine.box.classList.remove('is-turning');
    }, TURN_MS);
  }

  function push(view) {
    if (!root) return;
    stack.push(view);
    deep(stack.length, pop);
    turn(1);
    focusIn();
  }

  function pop() {
    if (!root) return;
    if (stack.length < 2) { close(); return; }
    var gone = stack.pop();
    deep(stack.length, pop);
    left(gone);
    turn(-1);
    var back = MM.dom.findByAttr(parts.pane, 'data-opens', gone.id);
    if (back) back.focus({ preventScroll: true });
    else focusIn();
  }

  function left(view) { if (view.closed) view.closed(); }

  /* *now*: another view opens in its place. */
  function close(now) {
    if (!root) return;
    var gone = root;
    var box = parts.box;
    var views = stack;
    root = parts = opener = null;
    stack = [];
    document.documentElement.classList.remove('has-lang-sheet');
    global.ModalA11y.onClosed(ID);
    gone.removeAttribute('id');
    gone.inert = true;
    gone.classList.add('is-leaving');
    views.forEach(left);
    deep(0);
    // Its animation starts a frame or more after this: a timer of the same length would cut its end off.
    box.addEventListener('animationend', function (e) { if (e.target === box) gone.remove(); });
    setTimeout(function () { gone.remove(); }, now === true || calm() ? 0 : LEAVE_MS);
  }

  /* On a phone its head is a handle: pulled down far or fast enough, it lets go. */
  function drag(box) {
    var from = null;
    var by = 0;
    var since = 0;
    box.addEventListener('pointerdown', function (e) {
      if (!phone() || !parts || !parts.head.contains(e.target) || e.target.closest('button')) return;
      from = e.clientY;
      by = 0;
      since = e.timeStamp;
      box.setPointerCapture(e.pointerId);
    });
    box.addEventListener('pointermove', function (e) {
      if (from === null) return;
      by = Math.max(0, e.clientY - from);
      box.style.translate = '0 ' + by + 'px';
    });
    function up(e) {
      if (from === null) return;
      from = null;
      if (e.type === 'pointerup' && (by > DRAG_AWAY || (by > 24 && by / (e.timeStamp - since) > .5))) { close(); return; }
      box.style.translate = '';
      if (by && !calm()) box.animate([{ translate: '0 ' + by + 'px' }, { translate: '0 0' }], { duration: 200, easing: 'ease-out' });
    }
    box.addEventListener('pointerup', up);
    box.addEventListener('pointercancel', up);
  }

  global.addEventListener('resize', function () { if (root) place(); });

  T.sheet = {
    show: show, push: push, pop: pop, render: render, redraw: redraw,
    close: function () { close(); },
    deep: deep,
    top: function () { return top() || null; }
  };
})(window);
