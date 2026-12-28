/* MM.controls: the controls a page of the panel saves with. Each gives {el, get, set, rest(on)};
   set() shows a value without saying anything, onChange hears what the person did, and rest(true)
   puts the control out of use. What presses or types here carries data-changes.

   toggle({label, value, onChange})
   choice({label, value, options: [[value, label] or {value, label, sub}], onChange})
   number({label, value, min, max, step, unit, stepper, onChange, onLeave})
   segments({label, value, options, onChange})
   field({label, value, type, placeholder, onSave})
   secret({label, saved, placeholder, onSave, onRemove}); get() is what is typed, set(saved)

   eye(input, what) puts the password page's eye at the end of *input*, a password field, and
   gives the box that holds both; *what* is the password in its name. */
(function () {
  'use strict';

  var MM = window.MM;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var secrets = 0;

  function off(node) { return node.getAttribute('aria-disabled') === 'true'; }

  function parts(node) {
    return node.hasAttribute('data-changes') ? [node] : MM.dom.qa('[data-changes]', node);
  }

  // What it marked itself is all it takes back, so a rest set by another stays. What
  // panel/offline.js put to rest is taken over, so that it stays so when mediaman answers.
  function resting(node, on) {
    parts(node).forEach(function (p) {
      if (on && (!off(p) || p.hasAttribute('data-offline'))) {
        p.removeAttribute('data-offline');
        p.removeAttribute('data-offline-typing');
        p.setAttribute('aria-disabled', 'true');
        p.setAttribute('data-rest', '');
        if (p.tagName === 'INPUT') p.readOnly = true;
      } else if (!on && p.hasAttribute('data-rest')) {
        p.removeAttribute('aria-disabled');
        p.removeAttribute('data-rest');
        if (p.tagName === 'INPUT') p.readOnly = false;
      }
    });
  }

  function control(node, get, set) {
    return { el: node, get: get, set: set, rest: function (on) { resting(node, on); } };
  }

  function option(o) { return Array.isArray(o) ? { value: o[0], label: o[1] } : o; }

  function toggle(o) {
    var button = el('button', 'tog', null, { type: 'button', role: 'switch', 'aria-label': o.label, 'data-changes': '' });
    function set(on) {
      button.classList.toggle('on', !!on);
      button.setAttribute('aria-checked', String(!!on));
    }
    function get() { return button.classList.contains('on'); }
    set(o.value);
    button.addEventListener('click', function () {
      if (off(button)) return;
      set(!get());
      if (o.onChange) o.onChange(get());
    });
    return control(button, get, set);
  }

  function choice(o) {
    var more = {};
    var select = el('select', 'inp', o.options.map(function (raw) {
      var opt = option(raw);
      if (opt.sub) more[opt.value] = opt.sub;
      return el('option', null, opt.label, { value: opt.value });
    }), { 'aria-label': o.label, 'data-changes': '' });
    MM.parts.subs(select, more);
    function set(v) { select.value = String(v); }
    set(o.value);
    var was = select.value;
    select.addEventListener('change', function () {
      if (off(select)) return set(was);
      was = select.value;
      if (o.onChange) o.onChange(was);
    });
    return control(select, function () { return select.value; }, function (v) { set(v); was = select.value; });
  }

  function stepButton(by, label) {
    var sign = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    sign.setAttribute('viewBox', '0 0 16 16');
    sign.setAttribute('aria-hidden', 'true');
    sign.setAttribute('focusable', 'false');
    var path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', by < 0 ? 'M3.5 8h9' : 'M3.5 8h9M8 3.5v9');
    sign.appendChild(path);
    return el('button', 'aio-step-b', sign, {
      type: 'button', tabindex: '-1', 'data-repeats': '', 'data-changes': '', 'aria-label': (by < 0 ? 'Less: ' : 'More: ') + label.toLowerCase()
    });
  }

  function number(o) {
    var step = o.step || 1;
    var input = el('input', o.stepper ? 'aio-step-v' : 'inp inp--num', null, {
      type: 'number', min: o.min, max: o.max, step: step, inputmode: 'numeric', 'aria-label': o.label, 'data-changes': ''
    });
    var value;
    var less = o.stepper && stepButton(-1, o.label);
    var more = o.stepper && stepButton(1, o.label);
    var box = o.stepper ?
      el('div', 'aio-step', [less, input, more]) :
      el('div', 'thresh-field', [input, o.unit && el('span', 'unit', o.unit)]);

    function clamp(n) {
      if (o.max !== undefined) n = Math.min(o.max, n);
      if (o.min !== undefined) n = Math.max(o.min, n);
      return n;
    }
    function set(v) {
      value = v;
      input.value = v;
      if (o.stepper) {
        less.disabled = o.min !== undefined && v <= o.min;
        more.disabled = o.max !== undefined && v >= o.max;
      }
    }
    function change(n) {
      if (n === value) return set(value);
      set(n);
      if (o.onChange) o.onChange(n);
    }
    set(o.value);
    input.addEventListener('change', function () {
      var typed = input.value.trim();
      if (off(input) || typed === '' || isNaN(+typed)) return set(value);
      change(clamp(Math.round(+typed / step) * step));
    });
    input.addEventListener('keydown', function (e) { if (e.key === 'Enter') input.blur(); });
    [less, more].forEach(function (b) {
      if (b) b.addEventListener('click', function () { if (!off(b)) change(clamp(value + (b === less ? -step : step))); });
    });
    box.addEventListener('focusout', function (e) { if (o.onLeave && !box.contains(e.relatedTarget)) o.onLeave(value); });
    var out = o.stepper && o.unit ? el('span', 'gl-unit', [box, el('span', 'aio-unit', o.unit)]) : box;
    return control(out, function () { return value; }, set);
  }

  function segments(o) {
    var options = o.options.map(option);
    var buttons = options.map(function (opt) {
      return el('button', 'aio-seg-b', opt.label, { type: 'button', role: 'radio', 'data-v': opt.value, 'data-changes': '' });
    });
    var box = el('div', 'aio-seg stx-seg', [el('span', 'aio-seg-thumb', null, { 'aria-hidden': 'true' })].concat(buttons),
      { role: 'radiogroup', 'aria-label': o.label });
    var value;
    function set(v) {
      var at = -1;
      options.forEach(function (opt, n) { if (String(opt.value) === String(v)) at = n; });
      value = at < 0 ? null : options[at].value;
      buttons.forEach(function (b, n) {
        b.setAttribute('aria-checked', String(n === at));
        b.tabIndex = n === Math.max(0, at) ? 0 : -1;
      });
      box.style.setProperty('--c', options.length);
      box.style.setProperty('--i', Math.max(0, at));
      box.toggleAttribute('data-none', at < 0);
    }
    set(o.value);
    function pick(b) {
      if (off(b)) return;
      var opt = options[buttons.indexOf(b)];
      if (opt.value === value) return;
      set(opt.value);
      if (o.onChange) o.onChange(value);
    }
    buttons.forEach(function (b) { b.addEventListener('click', function () { pick(b); }); });
    box.addEventListener('keydown', function (e) {
      var at = buttons.indexOf(e.target);
      if (at < 0 || !/^Arrow/.test(e.key)) return;
      e.preventDefault();
      var next = buttons[(at + (/Right|Down/.test(e.key) ? 1 : buttons.length - 1)) % buttons.length];
      next.focus();
      pick(next);
    });
    return control(box, function () { return value; }, set);
  }

  function saveButton(label) {
    return el('button', 'gl-btn gl-btn--main', 'Save', { type: 'button', 'aria-label': 'Save ' + label, 'data-changes': '' });
  }

  function field(o) {
    var input = el('input', 'inp', null, {
      type: o.type || 'text', 'aria-label': o.label, placeholder: o.placeholder, autocomplete: 'off', spellcheck: 'false', 'data-changes': ''
    });
    var save = saveButton(o.label);
    var box = el('span', 'gl-typed', [input, save]);
    var saved = '';
    function draw() { save.hidden = input.value === saved; }
    function set(v) {
      saved = String(v === null || v === undefined ? '' : v);
      input.value = saved;
      draw();
    }
    set(o.value);
    function send() {
      if (save.hidden || off(save) || off(input)) return;
      if (o.onSave) o.onSave(input.value);
    }
    input.addEventListener('input', draw);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); send(); }
    });
    save.addEventListener('click', send);
    return control(box, function () { return input.value; }, set);
  }

  /* Today's key field: a stored key is never sent to the page, only that there is one. */
  function secret(o) {
    var id = 'gl-secret-' + (++secrets);
    var input = el('input', 'inp inp--lg', null, {
      id: id, type: 'password', 'aria-label': o.label, autocomplete: 'off', spellcheck: 'false', 'data-changes': ''
    });
    function act(cls, words, name, changes) {
      return el('button', cls, words, { type: 'button', 'aria-label': name, 'data-changes': changes ? '' : null });
    }
    var reveal = act('inp-reveal', 'Show', 'Show ' + o.label);
    var cancel = act('inp-cancel', 'Cancel', 'Keep the saved ' + o.label);
    var replace = act('inp-replace', 'Replace', 'Replace the saved ' + o.label);
    var remove = act('inp-remove', 'Remove', 'Remove the saved ' + o.label, true);
    var save = saveButton(o.label);
    var box = el('div', 'inp-wrap inp-secret', [
      input,
      el('span', 'inp-secret-acts', [reveal, cancel]),
      el('div', 'inp-saved', [
        el('span', 'inp-saved-st', [icon('i-lock', 'inp-saved-ico'), 'Saved']),
        el('span', 'inp-secret-acts', [replace, remove])
      ]),
      save
    ]);
    var saved = false;
    function conceal() {
      input.type = 'password';
      reveal.textContent = 'Show';
      reveal.setAttribute('aria-label', 'Show ' + o.label);
    }
    function draw() {
      if (!input.value) conceal();
      box.classList.toggle('is-typed', !!input.value);
      save.hidden = !input.value;
    }
    function set(isSaved) {
      saved = !!isSaved;
      input.value = '';
      input.placeholder = saved ? 'New key' : o.placeholder || '';
      box.classList.toggle('is-saved', saved);
      box.classList.remove('is-replacing');
      draw();
    }
    set(o.saved);
    reveal.addEventListener('click', function () {
      var hidden = input.type === 'password';
      input.type = hidden ? 'text' : 'password';
      reveal.textContent = hidden ? 'Hide' : 'Show';
      reveal.setAttribute('aria-label', (hidden ? 'Hide ' : 'Show ') + o.label);
    });
    replace.addEventListener('click', function () {
      box.classList.add('is-replacing');
      input.focus();
    });
    cancel.addEventListener('click', function () {
      set(saved);
      replace.focus();
    });
    remove.addEventListener('click', function () { if (!off(remove) && o.onRemove) o.onRemove(); });
    function send() {
      if (!input.value || off(save) || off(input)) return;
      if (o.onSave) o.onSave(input.value);
    }
    input.addEventListener('input', draw);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); send(); }
    });
    save.addEventListener('click', send);
    return control(box, function () { return input.value; }, set);
  }

  var EYE = [
    ['path', { 'class': 'lid', d: 'M2.800 12C5.100 7.900 8.300 5.800 12 5.800s6.900 2.100 9.200 6.200c-2.300 4.100-5.500 6.200-9.200 6.200S5.100 16.100 2.800 12Z' }],
    ['circle', { 'class': 'ball', cx: '12', cy: '12', r: '2.800' }],
    ['path', { 'class': 'cut', pathLength: '1', d: 'M5 5 19 19' }],
    ['path', { 'class': 'slash', pathLength: '1', d: 'M5 5 19 19' }]
  ];
  var eyes = 0;

  function drawn(tag, attrs, kids) {
    var node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.keys(attrs).forEach(function (name) { node.setAttribute(name, attrs[name]); });
    (kids || []).forEach(function (kid) { node.appendChild(kid); });
    return node;
  }

  function showEye(button, input, on) {
    input.setAttribute('type', on ? 'text' : 'password');
    button.setAttribute('aria-pressed', String(on));
    button.title = on ? 'Hide' : 'Show';
  }

  function eye(input, what) {
    if (!input.id) input.id = 'gl-eyed-' + (++eyes);
    input.classList.add('pwd-inp');
    var button = el('button', 'pwd-eye', drawn('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true', focusable: 'false' },
      EYE.map(function (part) { return drawn(part[0], part[1]); })),
      { type: 'button', 'aria-label': 'Show ' + what, 'aria-controls': input.id });
    showEye(button, input, false);
    // The cursor stays in the field while its eye is pressed, where it was.
    button.addEventListener('mousedown', function (e) { e.preventDefault(); });
    button.addEventListener('click', function () {
      var from = input.selectionStart;
      var to = input.selectionEnd;
      showEye(button, input, button.getAttribute('aria-pressed') !== 'true');
      if (document.activeElement !== input) return;
      requestAnimationFrame(function () { input.setSelectionRange(from, to); });
    });
    var box = el('span', 'pwd-box');
    if (input.parentNode) input.parentNode.insertBefore(box, input);
    box.appendChild(input);
    box.appendChild(button);
    return box;
  }

  // A panel that is shut keeps no key on show.
  document.addEventListener('mm:you-hidden', function () {
    MM.dom.qa('.pwd-eye[aria-pressed="true"]').forEach(function (button) {
      showEye(button, button.parentNode.querySelector('input'), false);
    });
  });

  MM.controls = { toggle: toggle, choice: choice, number: number, segments: segments, field: field, secret: secret, eye: eye };
})();
