/**
 * panel/views.js — the frame of a panel page that has views of its own, each at a place below the
 * page's: the chain of views and their panels, and the parts the views are made of.
 *
 *   MM.panel.views({
 *     group: 'libraries',          the pane the page is in
 *     base: 'settings/libraries',  the place of the first view, registered as 'home'
 *     root: element,               holds the pane's .stx__body; a view's panel is put into it
 *     name: 'libraries',           the data-sec of the section the first view is in
 *     attr: 'data-files',          marks what a view draws into
 *     ids: ['library'],            the views whose place ends in an id: …/library-<id>
 *     load: function () {}         reads: on coming to the page, when it is told of again, and by
 *                                  Try again
 *   })
 *
 * gives {page, init(), renderAll(why, ids), top(), refused(at, message), lost}. `page` is what the
 * views are registered on and drawn with; nothing is drawn until page.data is set, and `lost` set
 * says the read failed. A view has title(v) and draw(v), and may have redraw(v, why, ids),
 * shown(v), gone(v), exists(v), refused(v, at, message) and waiting(v), the markup that shows in
 * place of the frame's own until the first read; page.waiting(v) is the frame's own, for a view
 * that reads more for itself. A place below the base that no view is registered for is left alone.
 *
 * Nothing here saves: a view sends each change through MM.save.through.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.panel = MM.panel || {};

  var LEAVE_MS = 270; // a view's slide (--dur-slow) has ended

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
    return '<span class="tog' + (on ? ' on' : '') + '" role="switch" tabindex="0" data-changes aria-checked="' + !!on +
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
        return '<button type="button" class="aio-seg-b" data-changes role="radio" data-v="' + esc(o[0]) + '" aria-checked="' + (i === at) +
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

  /* ── The frame ── */

  MM.panel.views = function (spec) {
    var BASE = spec.base;
    var WITH_ID = new RegExp('^(' + spec.ids.join('|') + ')-(.+)$');
    var views = {};
    var stack = []; // the views on show, the home view first
    var states = {}; // what open() handed to a view not yet drawn, by its path
    var root = spec.root;
    var showing = false;
    var reading = null; // the read under way
    var page = { data: null };
    var frame = { page: page, lost: false };

    function section() { return root.querySelector('.stx-sec[data-sec="' + spec.name + '"]'); }

    /* Whether a place is this frame's: its base, or below it under the name of one of its views. */
    function mine(path) {
      if (path === BASE) return true;
      if (path.indexOf(BASE + '/') !== 0) return false;
      var part = path.slice(BASE.length + 1).split('/')[0];
      var m = WITH_ID.exec(part);
      return !!views[m ? m[1] : part];
    }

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
      if (!mine(path)) return '';
      var chain = chainOf(path);
      var v = chain && chain[chain.length - 1];
      if (!v || v.name === 'home' || !page.data) {
        var sec = section();
        return sec ? sec.getAttribute('data-title') : '';
      }
      return views[v.name].title(v);
    }

    function head(v, sub) {
      return '<div class="setg-block-hd"><h2 tabindex="-1">' + esc(title(v.path)) + '</h2>' +
        (sub ? '<span class="sub">' + sub + '</span>' : '') + '</div>';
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
        panel.innerHTML = '<section class="stx-sec is-on"><div ' + spec.attr + '></div></section>';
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
      var under = !!root.querySelector('.stx__body--view:not(.is-ahead)');
      stack[0].el.classList.toggle('is-under', under);
      stack[0].el.inert = under;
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

    /* ── The pane ── */

    /* One asked for while another is under way starts after it, so the later one has the last word. */
    function read() {
      var next = reading ? reading.then(spec.load, spec.load) : spec.load();
      reading = next;
      if (!next) return;
      function done() { if (reading === next) reading = null; }
      next.then(done, done);
    }

    function onShown(e) {
      var d = e.detail || {};
      if (d.group !== spec.group) return;
      var on = mine(d.path);
      var was = showing;
      showing = on;
      if (on) {
        var chain = chainOf(d.path);
        if (chain) sync(chain, was);
        else setTimeout(function () { MM.you.go(BASE, { replace: true }); }, 0);
        if (!was || d.again) read();
      } else if (stack.length > 1) {
        sync([stack[0]], false);
      }
    }

    function onHidden(e) {
      if (e.detail && e.detail.group === spec.group) showing = false;
    }

    function init() {
      var drawn = '[' + spec.attr + ']';
      root.addEventListener('click', function (e) {
        if (e.target.closest(drawn) && e.target.closest('[data-view-retry]')) retry();
      });
      MM.you.frame(BASE, { title: title });
      document.addEventListener('mm:you-shown', onShown);
      document.addEventListener('mm:you-hidden', onHidden);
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
