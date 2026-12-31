/* MM.parts: what a page of the panel puts over itself or into its flow. A menu, a dialog, a
   question, "More", a button's wait, the message said after a change and the line for what is
   wrong. Every selector of the glass menu is opened here, so a page only writes a <select>.

   MM.parts.menu(button, items, now, then)   items: [value, label] or {value, label, sub, icon,
                                             danger, changes}; now null for a menu of actions;
                                             icon is a symbol's whole id, as 'i-trash'
   MM.parts.sheet({title, text, body, ok, no, danger, wide, changes, waiting}, then) -> {el, close}
                                             then(sheet) runs on the yes; false, or a promise of
                                             false, keeps it open
   MM.parts.confirm({title, text, ok, no, danger}) -> Promise<boolean>
   MM.parts.more(button) -> {el, get, set(open)}
   MM.parts.wait(button, words) -> done(said)
   MM.parts.say(text, {undo, error, dialog})
   MM.parts.note({tone: 'line', title, text, action: {label, onPress, href, go, changes} or two of them}) */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var PHONE = '(max-width: 699.98px)';
  var menu = null;
  var sheets = [];
  var asked = 0;
  var subs = new WeakMap(); // a select's options' second lines, by value

  function off(node) { return node.getAttribute('aria-disabled') === 'true' || node.disabled; }

  /* ---- menus ---- */

  function shut(back) {
    if (!menu) return;
    var m = menu;
    menu = null;
    m.el.classList.remove('is-on');
    m.at.setAttribute('aria-expanded', 'false');
    setTimeout(function () { m.el.remove(); }, 160);
    m.release();
    if (back) m.at.focus({ preventScroll: true });
  }

  function menuItem(item, now, n) {
    var on = now !== undefined && now !== null && String(item.value) === String(now);
    var acting = now === undefined || now === null;
    var mark = acting ? item.icon && icon(item.icon) : el('i', null, on ? icon('i-check') : null);
    var words = el('span', null, [item.label, item.sub && el('small', null, item.sub)]);
    return el('button', 'gl-menu__item' + (item.danger ? ' is-danger' : ''), [mark, words], {
      type: 'button',
      role: acting ? 'menuitem' : 'menuitemradio',
      'aria-checked': acting ? null : String(on),
      'data-n': n,
      'data-changes': item.changes ? '' : null
    });
  }

  function place(box, at) {
    var r = at.getBoundingClientRect();
    box.style.minWidth = Math.max(box.offsetWidth, Math.min(r.width, 260)) + 'px';
    var w = box.offsetWidth;
    var h = box.offsetHeight;
    var down = r.bottom + 8 + h < window.innerHeight - 12;
    var up = r.top - 8 - h > 12;
    box.style.left = Math.max(12, Math.min(r.right - w, window.innerWidth - w - 12)) + 'px';
    box.style.top = (down ? r.bottom + 8 : up ? r.top - 8 - h : Math.max(12, window.innerHeight - h - 12)) + 'px';
    box.style.transformOrigin = down ? '80% 0' : '80% 100%';
  }

  function filter(box, query) {
    var q = query.toLowerCase();
    MM.dom.qa('.gl-menu__item', box).forEach(function (b) {
      var words = b.textContent.toLowerCase();
      b.hidden = words.indexOf(q) !== 0 && !words.split(/[/ ]/).some(function (w) { return w.indexOf(q) === 0; });
    });
  }

  function openMenu(at, items, now, then) {
    if (menu) {
      var same = menu.at === at;
      shut();
      if (same) return null;
    }
    var list = items.map(function (i) { return Array.isArray(i) ? { value: i[0], label: i[1] } : i; });
    var rows = el('div', 'gl-menu__list', list.map(function (i, n) { return menuItem(i, now, n); }));
    var find = list.length > 12 ? el('input', null, null, {
      type: 'text', placeholder: 'Search', 'aria-label': 'Search the list', spellcheck: 'false'
    }) : null;
    var box = el('div', 'gl-menu', [find && el('label', 'gl-menu__find', [icon('i-magnifying-glass'), find]), rows], { role: 'menu' });
    D.body.appendChild(box);
    at.setAttribute('aria-haspopup', 'menu');
    at.setAttribute('aria-expanded', 'true');
    var release = window.UIFeedback.onBack(function () { shut(true); });
    menu = { el: box, at: at, release: release };
    place(box, at);
    box.getBoundingClientRect();
    box.classList.add('is-on');
    var checked = MM.dom.q('[aria-checked="true"]', box);
    if (checked) rows.scrollTop = checked.offsetTop - 80;
    (find || checked || MM.dom.q('button', box)).focus({ preventScroll: true });
    if (find) find.addEventListener('input', function () { filter(box, find.value); });
    box.addEventListener('click', function (e) {
      var b = e.target.closest('button');
      if (!b || off(b)) return;
      var item = list[+b.getAttribute('data-n')];
      shut(true);
      then(item.value, item);
    });
    return { el: box, close: shut };
  }

  function menuKeys(e) {
    var items = MM.dom.qa('.gl-menu__item', menu.el).filter(function (b) { return !b.hidden; });
    var i = items.indexOf(D.activeElement);
    var k = e.key;
    var handled = true;
    if (k === 'Escape' || k === 'Tab') shut(true);
    else if (/^Arrow(Up|Down)$|^Home$|^End$/.test(k)) {
      var step = k === 'ArrowDown' ? 1 : items.length - (i < 0 ? 0 : 1);
      if (items.length) items[k === 'Home' ? 0 : k === 'End' ? items.length - 1 : (i + step) % items.length].focus();
    } else if (k === 'Enter' && D.activeElement.tagName === 'INPUT') {
      if (items[0]) items[0].click();
    } else handled = false;
    if (handled) {
      e.preventDefault();
      e.stopPropagation();
    }
  }

  // Ahead of the panel, which would take Escape for a step back.
  window.addEventListener('keydown', function (e) { if (menu) menuKeys(e); }, true);

  window.addEventListener('pointerdown', function (e) {
    if (!menu || menu.el.contains(e.target) || menu.at.contains(e.target)) return;
    // On a phone the menu lies over a dim, so the tap that leaves it presses nothing behind it.
    if (window.matchMedia(PHONE).matches) {
      var swallow = function (c) { c.preventDefault(); c.stopPropagation(); };
      window.addEventListener('click', swallow, { capture: true, once: true });
      setTimeout(function () { window.removeEventListener('click', swallow, { capture: true }); }, 500);
    }
    shut();
  }, true);
  window.addEventListener('scroll', function (e) { if (menu && !menu.el.contains(e.target)) shut(); }, true);

  /* A select of the panel opens the glass menu, not the browser's. */
  function selectOpens(e) {
    var s = e.target.closest && e.target.closest('#you select, .gl-sheet select');
    if (!s || s.multiple || (e.type === 'keydown' && !/^(Enter| |ArrowDown)$/.test(e.key))) return;
    e.preventDefault();
    e.stopPropagation();
    if (off(s)) return;
    if (e.type === 'mousedown') s.focus({ preventScroll: true });
    var more = subs.get(s) || {};
    var changes = s.hasAttribute('data-changes');
    openMenu(s, Array.prototype.map.call(s.options, function (o) {
      return { value: o.value, label: o.textContent.trim(), sub: more[o.value], changes: changes };
    }), s.value, function (v) {
      if (v === s.value) return;
      s.value = v;
      s.dispatchEvent(new Event('change', { bubbles: true }));
    });
  }
  D.addEventListener('mousedown', selectOpens, true);
  D.addEventListener('keydown', selectOpens, true);

  /* ---- dialogs ---- */

  function sheet(o, then) {
    var id = 'gl-sheet-' + (++asked);
    var no = el('button', 'gl-btn', o.no || 'Cancel', { type: 'button', 'data-no': '' });
    var ok = o.ok === null ? null : el('button', 'gl-btn ' + (o.danger ? 'gl-btn--delete' : 'gl-btn--main'), o.ok || 'Save', {
      type: 'submit', 'data-changes': o.changes === false ? null : ''
    });
    var heading = el('h2', null, o.title);
    var form = el('form', 'gl-sheet' + (o.wide ? ' gl-sheet--wide' : ''),
      [heading, o.text && el('p', null, o.text)].concat(o.body || [], el('div', 'gl-acts', [no, ok])),
      { novalidate: '' });
    var veil = el('div', 'gl-veil', form, {
      id: id, role: o.danger ? 'alertdialog' : 'dialog', 'aria-modal': 'true', 'aria-label': o.title
    });
    D.body.appendChild(veil);
    // With nothing to fill in or say yes to, it opens at its top, not at Close below all it says.
    var first = MM.dom.q('[autofocus], input, select, textarea', form) || (ok ? no : heading);
    if (first === heading) heading.setAttribute('tabindex', '-1');
    first.setAttribute('data-modal-focus', '');

    var closed = false;
    var release;
    var self = { el: veil, ok: ok };
    var modal = MM.modal.setupDetail(veil, {
      activeClass: 'is-on',
      onClose: function () {
        if (closed) return;
        closed = true;
        sheets.splice(sheets.indexOf(self), 1);
        release();
        setTimeout(function () { veil.remove(); }, 200);
        if (o.onClose) o.onClose();
      }
    });
    self.close = modal.close;
    release = window.UIFeedback.onBack(modal.close);
    sheets.push(self);
    veil.getBoundingClientRect();
    modal.open();
    no.addEventListener('click', modal.close);

    var waiting = false;
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (waiting || !ok || off(ok)) return;
      var said = then && then(self);
      if (said === false) return;
      if (!said || typeof said.then !== 'function') return modal.close();
      waiting = true;
      var done = wait(ok, o.waiting || 'Checking…');
      said.then(function (yes) {
        waiting = false;
        done();
        if (yes !== false) modal.close();
      }, function () {
        waiting = false;
        done();
      });
    });
    return self;
  }

  /* The product's own question, so Escape, Back and the focus's return are as elsewhere. */
  function confirm(o) {
    var answer = window.UIFeedback.confirm({
      title: o.title,
      body: o.text,
      confirmLabel: o.ok,
      cancelLabel: o.no,
      confirmVariant: o.danger ? 'danger' : 'primary'
    });
    // The one just asked is the last drawn, and its yes the last of its buttons.
    var buttons = MM.dom.qa('.ui-confirm-overlay:not(.is-leaving) .ui-confirm-actions button');
    if (buttons.length) buttons[buttons.length - 1].setAttribute('data-changes', '');
    return answer;
  }

  /* ---- More ---- */

  function more(button) {
    var fold = button.nextElementSibling;
    function get() { return button.getAttribute('aria-expanded') === 'true'; }
    function set(open) {
      button.setAttribute('aria-expanded', String(!!open));
      fold.classList.toggle('is-open', !!open);
      fold.inert = !open;
    }
    return { el: button, get: get, set: set };
  }

  D.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('#you .gl-more');
    if (!b) return;
    var fold = more(b);
    fold.set(!fold.get());
  });

  /* ---- waiting ---- */

  // A busy button of the panel or its dialogs takes no second press, by pointer or by keyboard. A
  // busy box, as a list still loading, keeps its own buttons, and the pages under the panel theirs.
  var BUSY = '#you button[aria-busy="true"], #you li[aria-busy="true"], .gl-veil button[aria-busy="true"]';
  D.addEventListener('click', function (e) {
    if (!e.target.closest || !e.target.closest(BUSY)) return;
    e.preventDefault();
    e.stopPropagation();
  }, true);

  function wait(button, words) {
    var was = Array.prototype.slice.call(button.childNodes);
    var held = button.getAttribute('aria-disabled') !== 'true';
    button.style.minWidth = button.offsetWidth + 'px';
    button.setAttribute('aria-busy', 'true');
    if (held) button.setAttribute('aria-disabled', 'true');
    button.classList.add('is-busy');
    button.replaceChildren(el('i', 'gl-spin', null, { 'aria-hidden': 'true' }), D.createTextNode(words));
    var over = false;
    function rest() {
      button.replaceChildren.apply(button, was);
      button.style.minWidth = '';
      button.classList.remove('is-done');
    }
    return function (said) {
      if (over) return;
      over = true;
      button.classList.remove('is-busy');
      button.removeAttribute('aria-busy');
      if (held) button.removeAttribute('aria-disabled');
      if (typeof said !== 'string') return rest();
      button.replaceChildren(icon('i-check'), D.createTextNode(said));
      button.classList.add('is-done');
      setTimeout(function () { if (button.classList.contains('is-done')) rest(); }, 2600);
    };
  }

  /* ---- said ---- */

  function say(text, o) {
    o = o || {};
    var node = window.UIFeedback.toast(text, {
      variant: o.error ? 'error' : 'info',
      // The panel is a dialog itself: without naming it, Ctrl+Z would not reach the Undo.
      dialog: o.dialog || MM.dom.q('#you .you__panel'),
      action: o.undo ? { label: 'Undo', onClick: o.undo } : undefined
    });
    var undo = MM.dom.q('.ui-toast__action', node);
    if (undo) undo.setAttribute('data-changes', '');
    if (!MM.dom.q('svg', node)) node.insertBefore(icon(o.error ? 'i-triangle-exclamation' : 'i-check'), node.firstChild);
    return node;
  }

  /* ---- what is wrong ---- */

  function noteButton(action) {
    var attrs = { 'data-changes': action.changes ? '' : null };
    if (action.href) {
      attrs.href = action.href;
      return el('a', 'gl-btn', action.label, attrs);
    }
    attrs.type = 'button';
    var press = el('button', 'gl-btn', action.label, attrs);
    press.addEventListener('click', function () {
      if (off(press)) return;
      if (action.go) MM.you.go(action.go);
      else action.onPress(press);
    });
    return press;
  }

  function note(o) {
    var presses = [].concat(o.action || []).map(noteButton);
    var press = presses.length > 1 ? el('span', 'ad-two', presses) : presses[0];
    var words = el('span', 'st-note__t', [el('b', null, o.title), o.text && ' ', o.text && el('small', null, o.text)]);
    return el('div', 'st-note' + (o.tone === 'line' ? ' st-note--line' : ''),
      [el('span', 'st-note__ico', icon('i-triangle-exclamation')), words, press], { role: 'status' });
  }

  // Leaving the page takes what lies over it.
  D.addEventListener('mm:you-hidden', function () {
    shut();
    sheets.slice().forEach(function (s) { s.close(); });
  });

  MM.parts = {
    menu: openMenu,
    sheet: sheet,
    confirm: confirm,
    more: more,
    wait: wait,
    say: say,
    note: note,
    subs: function (select, map) { subs.set(select, map); }
  };
})();
