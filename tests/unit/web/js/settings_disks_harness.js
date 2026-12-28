// Runs the real settings/disks.js against the fake DOM and prints what it did as JSON.
// Usage: node settings_disks_harness.js draw '<json>'
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; this.append(...kids); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

function page(spec) {
  const doc = makeDocument();
  const events = [];
  const timers = [];
  const asked = [];
  let watching = null;
  doc.dispatchEvent = (e) => { events.push(e.type); (doc.listeners[e.type] || []).forEach((fn) => fn(e)); };
  const answers = spec.answers.slice();
  const ctx = {
    document: doc, console, Promise, JSON,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
    clearTimeout: (t) => { if (timers.includes(t)) timers.splice(timers.indexOf(t), 1); },
    IntersectionObserver: function (fn) { this.observe = () => { watching = fn; }; this.disconnect = () => { watching = null; }; },
    MM: {
      api: {
        poll: (fn) => fn,
        get: (url, opts) => {
          asked.push(opts && opts.recent ? 'recent' : 'new');
          const a = answers.shift();
          return a && !a.fail ? Promise.resolve(a) : Promise.reject({ status: a ? a.fail : 503, data: a && a.data });
        },
      },
    },
  };
  ctx.window = ctx;
  ctx.performance = performance;
  vm.createContext(ctx);
  ['core/dom.js', 'settings/disks.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const boxes = ['ov-disks', 'set-disks'].map((id) => doc.body.appendChild(build(doc, ['div', { id, class: 'is-loading' }])));
  let toggle = null;
  if (spec.toggle !== undefined) {
    toggle = doc.body.appendChild(build(doc, ['span', { 'data-toggle': '', 'data-target': 'eviction_mode', 'aria-checked': String(spec.toggle) }]));
  }
  return {
    doc, boxes, toggle, events, timers, asked,
    disks: ctx.MM.settings.disks,
    see: () => watching && watching([{ isIntersecting: true }]),
    unseen: () => watching && watching([{ isIntersecting: false }]),
  };
}

const text = (node, sel) => { const found = node.querySelector(sel); return found ? found.textContent : null; };

function look(box) {
  return {
    text: box.textContent,
    headline: text(box, '.dsk-sum'),
    outdated: box.classList.contains('is-outdated'),
    rows: box.querySelectorAll('.dsk-row').map((row) => ({
      name: text(row, '.dsk-row__n'),
      low: row.classList.contains('is-low'),
      figure: text(row, '.dsk-row__f'),
      line: text(row, '.dsk-row__w'),
      notes: row.querySelectorAll('.dsk-row__w').map((p) => p.textContent),
      opens: row.querySelectorAll('[data-space-open]').map((b) => b.getAttribute('data-space-open')),
      at: row.querySelectorAll('[data-space-disk]').map((b) => b.getAttribute('data-space-disk')),
      shut: row.querySelectorAll('[data-space-disk]').map((b) => !!b.parentNode.hidden),
      bar: row.querySelectorAll('.space-disk__part').map((p) => p.style['--w']),
    })),
    feet: box.querySelectorAll('.dsk-foot').map((foot) => foot.children.map((c) => c.textContent)),
    link: (box.querySelector('.dsk-link') || {}).href || null,
    retry: !!box.querySelector('.dsk-again'),
  };
}

const scenarios = {
  async draw(spec) {
    const p = page(spec);
    p.disks.init();
    await settle();
    const data = p.disks.data();
    const listed = (data && data.storage.disks) || [];
    return {
      ov: look(p.boxes[0]),
      set: look(p.boxes[1]),
      troubles: p.disks.troubles(),
      near: listed.map((d) => p.disks.near(d)),
      of: (spec.of || []).map((folder) => { const d = p.disks.of(folder); return d && d.key; }),
      events: p.events,
    };
  },

  // The eviction switch turned and not saved, then turned back.
  async turned(spec) {
    const p = page(spec);
    p.disks.init();
    await settle();
    const seen = () => ({ ov: look(p.boxes[0]), set: look(p.boxes[1]), troubles: p.disks.troubles().map((t) => t.case) });
    const before = seen();
    p.toggle.setAttribute('aria-checked', String(!spec.toggle));
    p.disks.repaint();
    const turned = seen();
    return { before, turned, asked: p.asked.length };
  },

  // Asking again while newer figures are on their way, only once a card is seen; then after a save.
  async follows(spec) {
    const p = page(spec);
    const out = [];
    const note = async () => {
      await settle();
      out.push([p.boxes[0].querySelector('.dsk-sum').textContent, p.boxes[1].classList.contains('is-outdated'), p.asked.length, p.timers.map((t) => t.ms)]);
    };
    const due = () => p.timers.splice(0).forEach((t) => t.fn());
    p.disks.init();
    await note();
    due();
    p.unseen();
    await settle();
    const unseen = p.asked.length;
    for (let i = 0; i < spec.looks; i++) {
      due();
      p.see();
      await note();
    }
    p.disks.refresh();
    await note();
    return { out, unseen, asked: p.asked };
  },

  // Overview's card told to have its own button for a disk, then the card drawn again.
  async led(spec) {
    const p = page(spec);
    p.disks.init();
    await settle();
    p.disks.lead(spec.lead);
    const told = { ov: look(p.boxes[0]), set: look(p.boxes[1]) };
    p.disks.repaint();
    return { told, redrawn: look(p.boxes[0]) };
  },

  // A save, after which the figures cannot be read again, then Try again.
  async lost(spec) {
    const p = page(spec);
    p.disks.init();
    await settle();
    p.disks.repaint();
    p.disks.refresh();
    await settle();
    const kept = look(p.boxes[1]);
    click(p.doc, p.boxes[1].querySelector('.dsk-again'));
    await settle();
    return { kept, came: look(p.boxes[1]) };
  },

  // A first reading still being taken, then the figures.
  async stillReading(spec) {
    const p = page(spec);
    p.disks.init();
    await settle();
    const waiting = { text: p.boxes[0].textContent, events: p.events.slice(), waits: p.timers.map((t) => t.ms) };
    p.timers.splice(0).forEach((t) => t.fn());
    p.see();
    await settle();
    return { waiting, came: look(p.boxes[0]) };
  },

  async triedAgain(spec) {
    const p = page(spec);
    Object.defineProperty(p.boxes[0], 'offsetHeight', { value: 356 });
    p.disks.init();
    await settle();
    const failed = { ov: look(p.boxes[0]), set: look(p.boxes[1]), data: p.disks.data(), height: p.boxes[0].style.minHeight };
    click(p.doc, p.boxes[1].querySelector('.dsk-again'));
    const asking = p.boxes[0].textContent;
    await settle();
    return { failed, asking, came: look(p.boxes[0]), events: p.events };
  },
};

scenarios[process.argv[2]](JSON.parse(process.argv[3])).then((out) => console.log(JSON.stringify(out)));
