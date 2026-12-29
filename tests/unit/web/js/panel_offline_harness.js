// Runs panel/offline.js with the real core/reach.js, panel/parts.js and ui-feedback.js against the
// fake DOM, and prints what each scenario saw as JSON. A press passes the window's capturing
// listeners first, as in a browser, and the DOM's watcher is told when a scenario says so.
// Usage: node panel_offline_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const AT = Date.UTC(2026, 11, 12, 20, 13, 55);

Node.prototype.replaceChildren = function (...kids) {
  this.childNodes.slice().forEach((c) => c.remove());
  this.append(...kids);
};
Object.defineProperty(Node.prototype, 'readOnly', {
  get() { return this.hasAttribute('readonly'); },
  set(on) { this.toggleAttribute('readonly', !!on); },
});

function page() {
  const doc = makeDocument();
  const captured = {};
  const heard = {};
  const clock = { now: AT };
  let server = null; // what the light ask finds: true it answers, null no answer yet
  let watching = null;
  let reread = 0;
  const ctx = {
    document: doc, console, Array, Math, Promise, WeakMap, parseFloat,
    navigator: { platform: 'Linux', onLine: true },
    performance: { now: () => (clock.now += 1000) },
    Date: class extends Date { static now() { return clock.now; } },
    setTimeout: (fn, ms) => { if (!ms) setImmediate(fn); return 1; }, clearTimeout: () => {}, requestAnimationFrame: () => {},
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ display: 'flex', visibility: 'visible', transitionDuration: '0s', transitionDelay: '0s', getPropertyValue: () => '' }),
    addEventListener: (type, fn, how) => {
      const list = how === true || (how && how.capture) ? captured : heard;
      (list[type] = list[type] || []).push(fn);
    },
    removeEventListener: () => {},
    MutationObserver: class {
      constructor(fn) { this.fn = fn; }
      observe() { watching = this.fn; }
      disconnect() { watching = null; }
    },
    innerWidth: 1800, innerHeight: 945,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'core/modal.js', 'modal-a11y.js', 'ui-feedback.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  require('./fake_reach')(ctx, () => server, true);
  ['panel/parts.js', 'panel/controls.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  ctx.MM.you = { reread: () => { reread += 1; } };
  vm.runInContext(fs.readFileSync(path.join(JS, 'panel/offline.js'), 'utf8'), ctx);
  const you = doc.body.appendChild(build(doc, ['div', { id: 'you' },
    ['section', { class: 'you__panel', 'aria-modal': 'true' }, ['div', { class: 'you__views' }]]]));
  const views = you.querySelector('.you__views');

  const hear = (type, target, extra) => {
    let stopped = false;
    const e = { type, target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, stopImmediatePropagation() { stopped = true; }, ...extra };
    (captured[type] || []).forEach((fn) => fn(e));
    if (!stopped) fire(doc, target, type, extra);
    return stopped;
  };
  const press = (el) => hear('click', el, { detail: 0 });
  const tick = () => { if (watching) watching([]); };
  const lose = () => {
    server = null;
    // Said only after a minute and a half of silence, failures never far apart.
    for (let i = 0; i < 10; i++) {
      clock.now += 10000;
      ctx.MM.reach.failed();
    }
    tick();
  };
  const back = async () => { ctx.MM.reach.answered(); await settle(); tick(); };
  /* A button that counts the presses that reach it, in *box*. */
  const button = (box, attrs = { 'data-changes': '' }) => {
    const el = box.appendChild(build(doc, ['button', attrs, 'Keep']));
    el.pressed = 0;
    el.addEventListener('click', () => { el.pressed += 1; });
    return el;
  };
  const line = () => doc.querySelector('.st-note--line');
  const online = () => { (heard.online || []).forEach((fn) => fn()); tick(); };
  return { online, doc, ctx, you, views, hear, press, tick, lose, back, button, line, reread: () => reread, up: () => { server = true; }, clock };
}

const scenarios = {
  async nothingIsSent() {
    const p = page();
    const { doc, ctx, views } = p;
    const before = p.button(views);
    const look = p.button(views, {});
    let undone = 0;
    const note = ctx.MM.parts.say('Saved', { undo: () => { undone += 1; } });
    const undo = note.querySelector('.ui-toast__action');
    undo.click = () => p.press(undo);
    p.lose();
    const during = p.button(views);
    p.tick();
    let answer = 'none';
    ctx.MM.parts.confirm({ title: 'Delete?', ok: 'Delete' }).then((yes) => { answer = yes; });
    p.tick();
    const [, yes] = doc.querySelectorAll('.ui-confirm-actions button');
    [before, during, yes, undo, look].forEach(p.press);
    doc.listeners.keydown.forEach((fn) => fn({ key: 'z', ctrlKey: true, target: doc.body, preventDefault() {}, stopPropagation() {} }));
    await settle();
    const resting = {
      pressed: [before.pressed, during.pressed, answer, undone, look.pressed],
      off: [before, during, yes, undo, look].map((b) => b.getAttribute('aria-disabled') === 'true'),
    };
    await p.back();
    [before, during, yes, undo].forEach(p.press);
    await settle();
    return {
      resting,
      after: { pressed: [before.pressed, during.pressed, answer, undone], off: [before, during].map((b) => b.getAttribute('aria-disabled')) },
    };
  },

  async keysChangesAndSubmits() {
    const p = page();
    const { doc, views, hear } = p;
    const form = views.appendChild(build(doc, ['form', {}, ['input', { 'data-changes': '' }], ['button', { type: 'submit', 'data-changes': '' }, 'Save']]));
    const plain = views.appendChild(build(doc, ['form', {}, ['input', {}]]));
    const [input] = form.children;
    const tried = () => ({
      enter: hear('keydown', input, { key: 'Enter' }),
      space: hear('keydown', input, { key: ' ' }),
      tab: hear('keydown', input, { key: 'Tab' }),
      escape: hear('keydown', input, { key: 'Escape' }),
      change: hear('change', input),
      submit: hear('submit', form),
      other: hear('submit', plain),
      typing: input.readOnly,
    });
    p.lose();
    const resting = tried();
    await p.back();
    return { resting, after: tried() };
  },

  // Changed by the person as the line comes up, before the page hears of it.
  async changedAsItWentSilent() {
    const p = page();
    const { doc, views, hear } = p;
    const add = (attrs) => views.appendChild(build(doc, ['input', { 'data-changes': '', ...attrs }]));
    const fields = {
      number: add({ type: 'number' }),
      limit: add({ type: 'text', inputmode: 'numeric', class: 'inp dl-num' }),
      words: add({ type: 'text' }),
    };
    Object.values(fields).forEach((el) => { el.value = '500'; hear('focusin', el); el.value = '77'; });
    fields.limit.setAttribute('data-typed', '');
    p.lose();
    Object.values(fields).forEach((el) => hear('change', el));
    await p.back();
    return {
      shows: Object.fromEntries(Object.entries(fields).map(([name, el]) => [name, el.value])),
      typed: fields.limit.hasAttribute('data-typed'),
    };
  },

  async restForAnotherReason() {
    const p = page();
    const held = p.button(p.views, { 'data-changes': '', 'aria-disabled': 'true' });
    const busy = p.button(p.views);
    const done = p.ctx.MM.parts.wait(busy, 'Sending…');
    p.lose();
    done();
    p.tick();
    const off = () => [held, busy].map((b) => b.getAttribute('aria-disabled'));
    const resting = off();
    await p.back();
    return { resting, after: off() };
  },

  async restAskedForDuringIt() {
    const p = page();
    const { ctx, views } = p;
    const field = (label) => {
      const made = ctx.MM.controls.field({ label, value: 'x' });
      views.appendChild(made.el);
      return made;
    };
    const taken = field('Taken');
    const freed = field('Freed');
    freed.rest(true);
    const state = (c) => {
      const [input, save] = c.el.children;
      return [input.getAttribute('aria-disabled'), save.getAttribute('aria-disabled'), input.readOnly];
    };
    p.lose();
    taken.rest(true);
    freed.rest(false);
    p.tick();
    const during = state(freed);
    await p.back();
    const after = { taken: state(taken), freed: state(freed) };
    taken.rest(false);
    return { during, after, later: state(taken) };
  },

  // The last answer comes an hour into a visit, and the page then reads nothing for three.
  async leftForHours() {
    const p = page();
    p.clock.now += 3600000;
    p.ctx.MM.reach.answered();
    p.clock.now += 3 * 3600000;
    p.lose();
    return p.line().querySelector('small').textContent;
  },

  async theLine() {
    const p = page();
    const { ctx } = p;
    const short = () => { ctx.MM.reach.failed(); p.tick(); return !!p.line(); };
    const early = short();
    await p.back();
    p.lose();
    const line = p.line();
    const said = {
      first: line.parentNode.children.indexOf(line) < line.parentNode.children.indexOf(p.views),
      words: [line.querySelector('b').textContent, line.querySelector('small').textContent],
      button: line.querySelector('button').textContent,
    };
    // A minute on, asked again in vain: the line and its time stay.
    p.clock.now += 60000;
    ctx.MM.reach.failed();
    p.tick();
    // The network back says nothing of mediaman: only an answer of its own does.
    p.online();
    const later = p.line() && p.line().querySelector('small').textContent;
    const count = p.doc.querySelectorAll('.st-note--line').length;
    p.up();
    p.press(line.querySelector('button'));
    await settle();
    return { early, said, later, count, gone: !p.line(), reread: p.reread() };
  },
};

Promise.resolve(scenarios[process.argv[2]]()).then((out) => process.stdout.write(JSON.stringify(out)));
