// Runs the real parts.js and controls.js, over the real ui-feedback.js and modal helpers, against the
// fake DOM, and prints what each scenario saw as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, fire, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const FILES = ['core/dom.js', 'core/modal.js', 'modal-a11y.js', 'ui-feedback.js', 'panel/parts.js', 'panel/controls.js'];

Node.prototype.replaceChildren = function (...kids) {
  this.childNodes.slice().forEach((c) => c.remove());
  this.append(...kids);
};
// A <select> answers for the option chosen, as a browser does.
Object.defineProperty(Node.prototype, 'options', { get() { return this.children; } });
Object.defineProperty(Node.prototype, 'value', {
  configurable: true,
  get() {
    if (this.tagName !== 'SELECT') return this._value === undefined ? (this.getAttribute('value') || '') : this._value;
    return this._value === undefined ? (this.children[0] ? this.children[0].getAttribute('value') : '') : this._value;
  },
  set(v) { this._value = String(v); },
});

// An input answers for its kind, as a browser does.
Object.defineProperty(Node.prototype, 'type', {
  configurable: true,
  get() { return this.getAttribute('type'); },
  set(v) { this.setAttribute('type', v); },
});

function page() {
  const doc = makeDocument();
  const winKeys = [];
  let now = 0; // each look at the clock is a second on, so no click comes too soon after a dialog opens
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, console, Array, Math, Date, Promise, WeakMap, parseFloat,
    performance: { now: () => (now += 1000) },
    setTimeout: () => 1, clearTimeout: () => {}, requestAnimationFrame: () => {},
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ display: 'flex', visibility: 'visible', transitionDuration: '0s', transitionDelay: '0s', getPropertyValue: () => '' }),
    addEventListener: (type, fn) => { if (type === 'keydown') winKeys.push(fn); },
    removeEventListener: () => {},
    innerWidth: 1800, innerHeight: 945,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  FILES.forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const you = doc.body.appendChild(build(doc, ['div', { id: 'you' }]));
  const key = (k) => {
    const e = { key: k, target: doc.activeElement, defaultPrevented: false, stopped: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; } };
    winKeys.forEach((fn) => fn(e));
    return e;
  };
  return { doc, ctx, you, key };
}

// The elements under *node*, itself included, that a press or typing would change something with.
const marked = (node) => [node, ...node.descendants()].filter((e) => e.hasAttribute('data-changes')).map((e) => e.className || e.tagName.toLowerCase());
const press = (doc, el) => click(doc, el, { detail: 0 });

const scenarios = {
  marks() {
    const { ctx } = page();
    const c = ctx.MM.controls;
    const options = [['a', 'A'], ['b', 'B']];
    return {
      toggle: marked(c.toggle({ label: 'T', value: true }).el),
      choice: marked(c.choice({ label: 'C', value: 'a', options }).el),
      number: marked(c.number({ label: 'N', value: 1 }).el),
      stepper: marked(c.number({ label: 'S', value: 1, stepper: true }).el),
      segments: marked(c.segments({ label: 'G', value: 'a', options }).el),
      field: marked(c.field({ label: 'F', value: 'x' }).el),
      secret: marked(c.secret({ label: 'K', saved: true }).el),
    };
  },

  eye() {
    const { doc, ctx, you } = page();
    const form = you.appendChild(build(doc, ['form', {}, ['input', { type: 'password' }]]));
    const input = form.querySelector('input');
    const box = ctx.MM.controls.eye(input, 'API key');
    const eye = box.querySelector('button');
    const look = () => [input.getAttribute('type'), eye.getAttribute('aria-pressed'), eye.getAttribute('aria-label')];
    const at = look();
    press(doc, eye);
    const shown = look();
    press(doc, eye);
    const hidden = look();
    press(doc, eye);
    // Closing the panel hides it again.
    doc.listeners['mm:you-hidden'].forEach((fn) => fn({ type: 'mm:you-hidden', detail: {} }));
    return {
      at, shown, hidden, closed: look(), inPlace: box.parentNode === form && input.parentNode === box,
      button: [eye.getAttribute('type'), marked(box)],
    };
  },

  rest() {
    const { doc, ctx, you } = page();
    const seen = [];
    const t = ctx.MM.controls.toggle({ label: 'T', value: false, onChange: (v) => seen.push(v) });
    you.appendChild(t.el);
    t.rest(true);
    press(doc, t.el);
    const resting = { disabled: t.el.getAttribute('aria-disabled'), seen: seen.length, on: t.get() };
    t.rest(false);
    press(doc, t.el);
    // A rest someone else set is not taken back.
    t.el.setAttribute('aria-disabled', 'true');
    t.rest(true);
    t.rest(false);
    return { resting, after: seen, others: t.el.getAttribute('aria-disabled') };
  },

  number() {
    const { doc, ctx, you } = page();
    const seen = [];
    const n = ctx.MM.controls.number({ label: 'N', value: 100, min: 10, max: 500, unit: 'GB', onChange: (v) => seen.push(v) });
    you.appendChild(n.el);
    const input = n.el.querySelector('input');
    const type = (v) => { input.value = v; fire(doc, input, 'change'); };
    type('900');
    type('');
    type('500');
    const shown = input.value;
    const s = ctx.MM.controls.number({ label: 'S', value: 1, min: 0, max: 2, stepper: true, onChange: (v) => seen.push(v) });
    you.appendChild(s.el);
    const [less, more] = s.el.querySelectorAll('button');
    press(doc, more);
    press(doc, more);
    return { seen, shown, atTop: more.disabled, lessFree: less.disabled };
  },

  segments() {
    const { doc, ctx, you } = page();
    const seen = [];
    const g = ctx.MM.controls.segments({ label: 'G', value: 'w', options: [['d', 'Daily'], ['w', 'Weekly']], onChange: (v) => seen.push(v) });
    you.appendChild(g.el);
    const radios = g.el.querySelectorAll('button');
    fire(doc, radios[1], 'keydown', { key: 'ArrowRight' });
    return { seen, checked: radios.map((r) => r.getAttribute('aria-checked')), stops: radios.map((r) => r.tabIndex), now: g.get() };
  },

  secret() {
    const { doc, ctx, you } = page();
    const s = ctx.MM.controls.secret({ label: 'Token', saved: true });
    you.appendChild(s.el);
    const q = (name) => s.el.querySelector(name);
    const input = q('input');
    const look = () => [input.type, q('.inp-reveal').textContent, q('.inp-reveal').getAttribute('aria-label')];
    press(doc, q('.inp-replace'));
    input.value = 'made-up';
    fire(doc, input, 'input');
    const out = { shown: (press(doc, q('.inp-reveal')), look()), hidden: (press(doc, q('.inp-reveal')), look()) };
    press(doc, q('.inp-reveal'));
    press(doc, q('.inp-cancel'));
    const has = (name) => s.el.classList.contains(name);
    return Object.assign(out, { cancelled: look(), value: s.get(), saved: has('is-saved'), replacing: has('is-replacing'), save: !q('.gl-btn').hidden });
  },

  field() {
    const { doc, ctx, you } = page();
    const saved = [];
    const f = ctx.MM.controls.field({ label: 'Address', value: 'a.example.com', onSave: (v) => saved.push(v) });
    you.appendChild(f.el);
    const input = f.el.querySelector('input');
    const save = f.el.querySelector('button');
    const before = save.hidden;
    input.value = 'b.example.com';
    fire(doc, input, 'input');
    const differs = save.hidden;
    fire(doc, input, 'keydown', { key: 'Enter' });
    f.set('b.example.com');
    return { before, differs, saved, after: save.hidden };
  },

  async asks() {
    const { doc, ctx } = page();
    ctx.MM.parts.confirm({ title: 'Unpair?', ok: 'Unpair', danger: true });
    const buttons = doc.querySelectorAll('.ui-confirm-actions button');
    let undone = 0;
    const note = ctx.MM.parts.say('Saved', { undo: () => { undone += 1; } });
    const undo = note.querySelector('.ui-toast__action');
    press(doc, undo);
    // The panel is itself a dialog: Ctrl+Z still reaches the Undo of what was said in it.
    ctx.UIFeedback.dismissConfirm();
    doc.querySelectorAll('.ui-confirm-overlay').forEach((o) => o.remove());
    doc.getElementById('you').appendChild(build(doc, ['section', { class: 'you__panel', 'aria-modal': 'true' }]));
    let byKeys = 0;
    ctx.MM.parts.say('Saved again', { undo: () => { byKeys += 1; } });
    doc.querySelectorAll('.ui-toast__action').forEach((b) => { b.click = () => press(doc, b); });
    doc.listeners.keydown.forEach((fn) => fn({ key: 'z', ctrlKey: true, target: doc.body, preventDefault() {}, stopPropagation() {} }));
    return { no: buttons[0].hasAttribute('data-changes'), yes: buttons[1].hasAttribute('data-changes'), undo: undo.hasAttribute('data-changes'), undone, byKeys };
  },

  menu() {
    const { doc, ctx, you, key } = page();
    const at = you.appendChild(build(doc, ['button', {}]));
    const chosen = [];
    ctx.MM.parts.menu(at, [{ value: 'del', label: 'Delete', changes: true, danger: true }, ['see', 'See']], null, (v) => chosen.push(v));
    const items = doc.querySelectorAll('.gl-menu__item');
    const changes = items.map((i) => i.hasAttribute('data-changes'));
    const esc = key('Escape');
    const shut = !doc.querySelector('.gl-menu.is-on');
    const quiet = key('Escape');
    ctx.MM.parts.menu(at, [['see', 'See']], null, (v) => chosen.push(v));
    press(doc, doc.querySelectorAll('.gl-menu.is-on .gl-menu__item')[0]);
    return { changes, stopped: esc.stopped && esc.defaultPrevented, shut, after: quiet.stopped, chosen, focused: doc.activeElement === at };
  },

  async sheet() {
    const { doc, ctx } = page();
    const answers = [() => false, () => Promise.resolve(false), () => Promise.reject(new Error('refused')), () => true];
    const s = ctx.MM.parts.sheet({ title: 'New key', ok: 'Check and save' }, () => answers.shift()());
    const form = s.el.querySelector('form');
    const open = [];
    for (let i = 0; i < 4; i++) {
      fire(doc, form, 'submit');
      await settle();
      open.push(s.el.classList.contains('is-on'));
    }
    return { open, ok: s.ok.hasAttribute('data-changes'), words: s.ok.textContent };
  },

  moreAndWait() {
    const { doc, ctx, you } = page();
    const more = you.appendChild(build(doc, ['div', {}, ['button', { class: 'gl-more', 'aria-expanded': 'false' }, 'More'], ['div', { class: 'gl-fold' }]]));
    const [button, fold] = more.children;
    fold.inert = true;
    press(doc, button);
    const opened = { expanded: button.getAttribute('aria-expanded'), inert: fold.inert };
    const send = you.appendChild(build(doc, ['button', {}, 'Send']));
    const done = ctx.MM.parts.wait(send, 'Sending…');
    let heard = 0;
    send.addEventListener('click', () => { heard += 1; });
    press(doc, send);
    const busy = { words: send.textContent, disabled: send.getAttribute('aria-disabled'), heard };
    done();
    return { opened, busy, back: { words: send.textContent, disabled: send.getAttribute('aria-disabled') } };
  },

  busyWhere() {
    const { doc, ctx, you } = page();
    const heard = (button) => {
      let n = 0;
      button.addEventListener('click', () => { n += 1; });
      press(doc, button);
      return n;
    };
    const busy = (parent) => parent.appendChild(build(doc, ['button', { 'aria-busy': 'true' }, 'More']));
    const row = you.appendChild(build(doc, ['ul', {}, ['li', { 'aria-busy': 'true' }, ['button', {}, 'Keep']]]));
    const sheet = ctx.MM.parts.sheet({ title: 'T', ok: 'Go' });
    ctx.MM.parts.wait(sheet.ok, 'Going…');
    return { outside: heard(busy(doc.body)), inside: heard(busy(you)), row: heard(row.querySelector('button')), dialog: heard(sheet.ok) };
  },
};

(async () => {
  const out = {};
  for (const name of Object.keys(scenarios)) out[name] = await scenarios[name]();
  console.log(JSON.stringify(out));
})();
