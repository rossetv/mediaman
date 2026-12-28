/**
 * settings/views.js — the frame of a Settings section that has views of its own, each at an address
 * below the section's: the chain of views and their panels, the section's own save bar, and the
 * parts the views are made of.
 *
 *   MM.settings.views({
 *     base: 'settings/libraries',  the address of the first view, registered as 'home'
 *     name: 'libraries',           the section's data-sec; its bar is #setg-<name>-bar
 *     attr: 'data-files',          marks what a view draws into
 *     ids: ['library'],            the views whose address ends in an id: …/library-<id>
 *     load: function () {}         reads: on coming to the section, and by Try again
 *   })
 *
 * gives {page, bar, init(), renderAll(why, ids), top(), refused(at, message), lost}. `page` is what
 * the views are registered on and drawn with; nothing is drawn until page.data is set, and `lost`
 * set says the read failed. A view's contract is at the top of files/core.js; one may also have
 * waiting(v), the markup that shows in place of the frame's own until the first read. The frame's
 * own is page.waiting(v), for a view that reads more for itself.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var LEAVE_MS = 270; // a view's slide (--dur-slow) has ended
  var SAVED_MS = 1400;

  /* ── Small parts ── */

  function esc(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
  }

  function ico(name, cls) {
    return '<svg class="ico' + (cls ? ' ' + cls : '') + '" aria-hidden="true" focusable="false"><use href="#' + name + '"/></svg>';
  }

  function plural(n, word) { return n.toLocaleString('en-GB') + ' ' + word + (n === 1 ? '' : 's'); }

  function join(list) {
    return list.length < 2 ? list.join('') : list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1];
  }

  function still() { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }
  function wide() { return !!(window.matchMedia && window.matchMedia('(min-width: 1000px)').matches); }

  function row(label, sub, control, attrs) {
    return '<div class="setg-row"' + (attrs ? ' ' + attrs : '') + '><div><div class="setg-row-lbl">' + label + '</div>' +
      (sub ? '<div class="setg-row-sub">' + sub + '</div>' : '') + '</div><div>' + control + '</div></div>';
  }

  function tog(key, on, label) {
    return '<span class="tog' + (on ? ' on' : '') + '" role="switch" tabindex="0" aria-checked="' + !!on +
      '" aria-label="' + esc(label) + '" data-tog="' + key + '"></span>';
  }

  function setTog(el, on) {
    el.classList.toggle('on', !!on);
    el.setAttribute('aria-checked', String(!!on));
  }

  function wireTog(el, changed) {
    function flip() {
      var on = !el.classList.contains('on');
      setTog(el, on);
      changed(on);
    }
    el.addEventListener('click', flip);
    el.addEventListener('keydown', function (e) {
      if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); }
    });
  }

  /* A choice of a few; *options* are [value, label]. A value none of them has lights none. */
  function seg(key, options, value, label) {
    var at = options.map(function (o) { return o[0]; }).indexOf(value);
    return '<div class="aio-seg stx-seg" role="radiogroup" aria-label="' + esc(label) + '" data-seg="' + key +
      '" style="--c:' + options.length + ';--i:' + Math.max(0, at) + '"' + (at < 0 ? ' data-none' : '') +
      '><span class="aio-seg-thumb" aria-hidden="true"></span>' + options.map(function (o, i) {
        return '<button type="button" class="aio-seg-b" role="radio" data-v="' + esc(o[0]) + '" aria-checked="' + (i === at) +
          '" tabindex="' + (i === Math.max(0, at) ? 0 : -1) + '">' + esc(o[1]) + '</button>';
      }).join('') + '</div>';
  }

  function setSeg(el, value) {
    var buttons = Array.prototype.slice.call(el.querySelectorAll('.aio-seg-b'));
    var at = buttons.map(function (b) { return b.getAttribute('data-v'); }).indexOf(value);
    if (at < 0) el.setAttribute('data-none', '');
    else { el.removeAttribute('data-none'); el.style.setProperty('--i', at); }
    buttons.forEach(function (b, i) {
      b.setAttribute('aria-checked', String(i === at));
      b.setAttribute('tabindex', i === Math.max(0, at) ? '0' : '-1');
    });
  }

  function wireSeg(el, changed) {
    el.addEventListener('click', function (e) {
      var b = e.target.closest('.aio-seg-b');
      if (!b) return;
      setSeg(el, b.getAttribute('data-v'));
      changed(b.getAttribute('data-v'));
    });
    el.addEventListener('keydown', function (e) {
      var by = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!by) return;
      e.preventDefault();
      var buttons = Array.prototype.slice.call(el.querySelectorAll('.aio-seg-b'));
      var next = buttons[(buttons.indexOf(document.activeElement) + by + buttons.length) % buttons.length];
      next.focus();
      next.click();
    });
  }

  function foldHtml(inner, open, attrs) {
    return '<div class="setg-fold' + (open ? '' : ' is-shut') + '"' + (attrs ? ' ' + attrs : '') +
      '><div class="setg-fold-inner">' + inner + '</div></div>';
  }

  function fold(el, open, now) {
    if (el.classList.contains('is-shut') === !open) return;
    if (now || still()) { el.classList.toggle('is-shut', !open); return; }
    el.classList.add('is-moving');
    void el.offsetHeight;
    el.classList.toggle('is-shut', !open);
    clearTimeout(el.foldTimer);
    el.foldTimer = setTimeout(function () { el.classList.remove('is-moving'); }, LEAVE_MS);
  }

  /* Folds a row or card away and takes it out; the Promise settles once it is gone. */
  function leave(node) {
    var settled = MM.dom.moving();
    return new Promise(function (done) {
      if (still()) { node.remove(); settled(); done(); return; }
      node.style.height = node.offsetHeight + 'px';
      node.classList.add('stx-leaving');
      void node.offsetHeight;
      node.style.height = 0;
      setTimeout(function () { node.remove(); settled(); done(); }, LEAVE_MS);
    });
  }

  function tellPage() {
    if (MM.settings.savebar && MM.settings.savebar.tellPage) MM.settings.savebar.tellPage();
  }

  /* ── The frame ── */

  MM.settings.views = function (spec) {
    var BASE = spec.base;
    var WITH_ID = new RegExp('^(' + spec.ids.join('|') + ')-(.+)$');
    var views = {};
    var stack = []; // the views on show, the home view first
    var states = {}; // what open() handed to a view not yet drawn, by its path
    var root = null;
    var barEl = null;
    var showing = false;
    var hideTimer = null;
    var lastIn = null;
    var page = { data: null };
    var frame = { page: page, lost: false };

    function section() { return root && root.querySelector('.stx-sec[data-sec="' + spec.name + '"]'); }

    /* The views a path stands for, the home view first; null where it names one there is not. */
    function chainOf(path) {
      var parts = String(path).split('/').slice(BASE.split('/').length);
      var at = BASE;
      var chain = [{ name: 'home', arg: null, path: BASE }];
      for (var i = 0; i < parts.length; i++) {
        var m = WITH_ID.exec(parts[i]);
        at += '/' + parts[i];
        chain.push({ name: m ? m[1] : parts[i], arg: m ? m[2] : null, path: at });
      }
      return chain.every(function (v) { return views[v.name]; }) ? chain : null;
    }

    function title(path) {
      var chain = chainOf(path);
      var v = chain && chain[chain.length - 1];
      if (!v || v.name === 'home' || !page.data) {
        var sec = section();
        return sec ? sec.getAttribute('data-title') : '';
      }
      return views[v.name].title(v);
    }

    function head(v, sub) {
      var above = v.path === BASE ? '' : v.path.split('/').slice(0, -1).join('/');
      return '<div class="setg-block-hd">' +
        (above ? '<button type="button" class="stx-up" data-view-up>' + ico('i-chevron-left') + '<span>' + esc(title(above)) + '</span></button>' : '') +
        '<h2 tabindex="-1">' + esc(title(v.path)) + '</h2>' + (sub ? '<span class="sub">' + sub + '</span>' : '') + '</div>';
    }

    function waiting(v) {
      if (frame.lost) {
        return head(v) + '<div class="setg-card"><div class="tv-empty"><b>These didn’t load.</b>' +
          '<button type="button" class="setg-retry" data-view-retry>Try again</button></div></div>';
      }
      return head(v) + '<div class="yo-group" aria-busy="true">' + [90, 130, 110].map(function (width) {
        return '<div class="yo-row stx-skel"><span class="skel yo-row__ico"></span><span class="yo-row__label">' +
          '<span class="skel skel--line" style="width:' + width + 'px"></span>' +
          '<span class="skel skel--line" style="width:' + (width + 60) + 'px"></span></span></div>';
      }).join('') + '</div><span class="sr-only" role="status">Loading</span>';
    }

    function render(v, why, ids) {
      var view = views[v.name];
      if (!page.data) {
        v.body.innerHTML = view.waiting && !frame.lost ? view.waiting(v) : waiting(v);
        v.drawn = false;
        return;
      }
      if (view.exists && !view.exists(v)) {
        // After the step under way: the pane takes one at a time.
        setTimeout(function () { if (showing && stack.indexOf(v) !== -1) MM.you.go(BASE, { replace: true }); }, 0);
        return;
      }
      v.body.closest('.stx-sec').setAttribute('aria-label', title(v.path));
      if (!v.drawn) {
        v.drawn = true;
        view.draw(v);
        if (view.shown) window.requestAnimationFrame(function () { view.shown(v); });
      } else if (view.redraw) {
        view.redraw(v, why, ids);
      } else {
        var at = v.el.scrollTop;
        view.draw(v);
        v.el.scrollTop = at;
      }
    }

    function renderAll(why, ids) {
      stack.forEach(function (v) { render(v, why, ids); });
      if (showing && MM.you) MM.you.retitle();
    }

    function push(at, animate) {
      var v = { name: at.name, arg: at.arg, path: at.path, state: states[at.path] || {} };
      delete states[at.path];
      if (!stack.length) {
        v.el = root.querySelector('.stx__body');
        v.body = section().querySelector('[' + spec.attr + ']');
      } else {
        var panel = document.createElement('div');
        panel.className = 'stx__body stx__body--view' + (animate ? ' is-ahead' : '');
        panel.innerHTML = '<section class="stx-sec is-on"><div ' + spec.attr + ' data-own-bar></div></section>';
        root.insertBefore(panel, stack[stack.length - 1].el.nextSibling);
        v.el = panel;
        v.body = panel.querySelector('[' + spec.attr + ']');
      }
      stack.push(v);
      MM.dom.placed(v.el, 'mine');
      render(v);
      if (animate && stack.length > 1) {
        void v.el.offsetWidth;
        v.el.classList.remove('is-ahead');
      }
    }

    function pop(animate) {
      var v = stack.pop();
      if (views[v.name].gone && v.drawn) views[v.name].gone(v);
      v.el.inert = true;
      if (stack.length) MM.dom.placed(stack[stack.length - 1].el, 'mine');
      if (!animate || still()) { v.el.remove(); return; }
      v.el.classList.add('is-ahead');
      setTimeout(function () { v.el.remove(); }, LEAVE_MS);
    }

    function sync(chain, animate) {
      var had = stack.length;
      var kept = 0;
      while (kept < stack.length && kept < chain.length && stack[kept].path === chain[kept].path) kept++;
      while (stack.length > Math.max(kept, 1)) pop(animate);
      var back = animate && had > stack.length && chain.length === stack.length;
      chain.slice(stack.length).forEach(function (at) { push(at, animate); });
      var top = stack[stack.length - 1];
      if (back) render(top, 'back');
      stack.slice(1).forEach(function (v) {
        v.el.classList.toggle('is-under', v !== top);
        v.el.inert = v !== top;
      });
      // The first panel holds every section: it is under while any view, of any section, is over it.
      var under = !!root.querySelector('.stx__body--view:not(.is-ahead)');
      stack[0].el.classList.toggle('is-under', under);
      // With another section on show, the section list says whether that panel is out of reach.
      if (showing) stack[0].el.inert = under;
      // On a wide screen the pane's title says Settings, so the focus goes to the view's own.
      var heading = animate && wide() && stack.length > had && top.el.querySelector('h2');
      if (heading) heading.focus({ preventScroll: true });
    }

    function open(path, state) {
      states[path] = state;
      MM.you.go(path);
    }

    /* The button goes with the press: the focus goes to what takes its place. */
    function retry() {
      var top = stack[stack.length - 1];
      spec.load().then(function () {
        if (document.activeElement && document.activeElement !== document.body) return;
        var to = top.body.querySelector('[data-view-retry]') || top.body.querySelector('h2');
        if (to) to.focus({ preventScroll: true });
      });
    }

    /* ── The save bar ── */

    function part(sel) { return barEl.querySelector(sel); }

    function button(label, busy) {
      var b = part('[data-save]');
      var spinner = b.querySelector('.btn-spinner');
      var words = b.childNodes[b.childNodes.length - 1];
      // A field that saves on leaving calls this between the press and the release of this very
      // button: a node replaced there gets no click, so only the words' own text is changed.
      if (!words || words.nodeType !== 3) words = b.appendChild(document.createTextNode(''));
      if (words.textContent !== label) words.textContent = label;
      if (busy && !spinner) b.insertAdjacentHTML('afterbegin', '<span class="btn-spinner"></span>');
      else if (!busy && spinner) spinner.remove();
      b.disabled = !!busy;
      part('[data-discard]').hidden = !!busy;
    }

    function say(message, note) {
      part('.sb-msg').textContent = message;
      part('.stx-save__note').textContent = note;
    }

    function hideBar() {
      if (!barEl.classList.contains('on')) return;
      barEl.classList.remove('on', 'is-error');
      barEl.classList.add('is-leaving');
      hideTimer = setTimeout(function () { barEl.classList.remove('is-leaving', 'is-saved'); }, still() ? 0 : 210);
    }

    function up() {
      clearTimeout(hideTimer);
      barEl.classList.remove('is-leaving', 'is-saved', 'is-error');
      barEl.classList.add('on');
    }

    // A save leaves nothing in the bar to press: a keyboard's focus goes back where it was working.
    function giveFocusBack() {
      var active = document.activeElement;
      if (active && active !== document.body && !barEl.contains(active)) return;
      var top = stack[stack.length - 1];
      var to = lastIn && document.body.contains(lastIn) ? lastIn : top && top.el.querySelector('h2');
      if (to) to.focus({ preventScroll: true });
    }

    var bar = frame.bar = {
      say: say,
      label: function () { return part('[data-save]').textContent; },
      unsaved: function (message, note, label) { up(); say(message, note); button(label); tellPage(); },
      saving: function (message) {
        // What the last try said is not of this one.
        var note = barEl.classList.contains('is-error') ? '' : part('.stx-save__note').textContent;
        up();
        say(message, note);
        button('Saving…', true);
        tellPage();
      },
      // Nothing waits: the bar goes, unless it is saying that it saved.
      clear: function () { if (!barEl.classList.contains('is-saved')) hideBar(); tellPage(); },
      // Before the views redraw, so that one which then finds nothing to save does not take the bar away.
      stored: function () { barEl.classList.add('is-saved'); },
      saved: function (message, note, fromKeyboard) {
        barEl.classList.add('on', 'is-saved');
        say(message, note);
        button('Saved ✓');
        part('[data-save]').disabled = true;
        part('[data-discard]').hidden = true;
        if (fromKeyboard) giveFocusBack();
        hideTimer = setTimeout(function () { hideBar(); tellPage(); }, SAVED_MS);
      },
      failed: function (message, label) {
        barEl.classList.add('is-error', 'on');
        say('Not saved', message);
        button(label || 'Try Again');
        tellPage();
      },
      // *asks*, where given, says what Discard puts back when that is more than this section; or nothing.
      wire: function (save, discard, asks) {
        part('[data-save]').addEventListener('click', function (e) { save(e.detail === 0); });
        part('[data-discard]').addEventListener('click', function () {
          // Safari gives a pressed button no focus, and the dialog hands the focus back to what had it.
          part('[data-discard]').focus({ preventScroll: true });
          window.UIFeedback.confirm({
            title: 'Discard unsaved changes?',
            body: (asks && asks()) || section().getAttribute('data-title') + ' goes back to how it was last saved.',
            confirmLabel: 'Discard',
            confirmVariant: 'danger'
          }).then(function (yes) { if (yes) discard(); });
        });
      }
    };

    /* ── The pane ── */

    function onShown(e) {
      var d = e.detail || {};
      if (d.group !== 'settings') return;
      var on = d.view === BASE || d.view.indexOf(BASE + '/') === 0;
      var was = showing;
      showing = on;
      barEl.hidden = !on;
      if (on) {
        var chain = chainOf(d.view);
        if (chain) sync(chain, was);
        else setTimeout(function () { MM.you.go(BASE, { replace: true }); }, 0);
        if (!was) spec.load();
      } else if (stack.length > 1) {
        sync([stack[0]], false);
      }
      tellPage();
    }

    function onHidden(e) {
      if (!e.detail || e.detail.group !== 'settings') return;
      showing = false;
      tellPage();
    }

    function init() {
      root = document.querySelector('.setg-pg[data-stx]');
      barEl = document.getElementById('setg-' + spec.name + '-bar');
      if (!root || !barEl) return false;
      var mine = '[' + spec.attr + ']';
      root.addEventListener('click', function (e) {
        if (!e.target.closest(mine)) return;
        if (e.target.closest('[data-view-up]')) MM.you.up(true);
        else if (e.target.closest('[data-view-retry]')) retry();
      });
      root.addEventListener('focusin', function (e) {
        if (e.target.closest(mine)) lastIn = e.target;
      });
      document.addEventListener('mm:you-shown', onShown);
      document.addEventListener('mm:you-hidden', onHidden);
      return true;
    }

    Object.assign(page, {
      register: function (name, view) { views[name] = view; },
      open: open,
      up: function () { MM.you.up(); },
      title: title,
      head: head,
      waiting: waiting,
      renderAll: renderAll,
      esc: esc,
      ico: ico,
      plural: plural,
      join: join,
      row: row,
      tog: tog,
      setTog: setTog,
      wireTog: wireTog,
      seg: seg,
      setSeg: setSeg,
      wireSeg: wireSeg,
      foldHtml: foldHtml,
      fold: fold,
      leave: leave
    });

    frame.init = init;
    frame.renderAll = renderAll;
    frame.top = function () { return stack[stack.length - 1]; };
    frame.refused = function (at, message) {
      var v = stack[stack.length - 1];
      if (at && v && v.drawn && views[v.name].refused) views[v.name].refused(v, at, message);
    };
    return frame;
  };
})();
