// Runs watch/tracks.js's Add a language sheet, opened over a title's page, in a fake DOM: whether the
// page is marked as having it open, after each way it closes.
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

function load() {
  const doc = makeDocument();
  const timers = [];
  const window = {
    performance,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ borderTopLeftRadius: '0px', getPropertyValue: () => '' }),
  };
  const ctx = vm.createContext({
    document: doc, window, setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout() {},
    Intl, console,
  });
  window.document = doc;
  ctx.window = window;
  vm.runInContext('var MM = window.MM = {};', ctx);
  ['core/dom.js', 'watch/tracks.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const MM = window.MM;
  // The language panel's first view: a close button and a language to pick.
  MM.languages = {
    create: (c) => ({ key: c.key, opened() {}, closed() {},
      pageView: () => ({ el: build(doc, ['div', {}, ['button', { 'data-av-close': '' }], ['div', {}, ['button', { class: 'player-av-row', role: 'radio', 'aria-checked': 'false', 'data-subtitle': '7' }]]]) }) }),
  };
  const host = doc.body.appendChild(doc.createElement('div'));
  const trigger = host.appendChild(doc.createElement('button'));
  const chooser = MM.tracks.create({ wraps: [], host, pick() {} });
  chooser.set({ key: '41', title: 'A show', audio_tracks: [], subtitle_tracks: [] });
  const marked = () => doc.documentElement.classList.contains('has-lang-sheet');
  const box = () => doc.querySelector('.lp-dialog:not(.is-leaving)');
  const runTimers = () => { while (timers.length) timers.splice(0).forEach((fn) => fn && fn()); };
  return { doc, chooser, trigger, marked, box, runTimers };
}

async function main() {
  const out = {};
  const ways = {
    escape: (p) => { const b = p.box(); (b.listeners.keydown || []).forEach((fn) => fn({ key: 'Escape', target: b, preventDefault() {}, stopPropagation() {} })); },
    closeButton: (p) => click(p.doc, p.box().querySelector('[data-av-close]')),
    backdrop: (p) => click(p.doc, p.doc.querySelector('.lp-dialog-veil')),
    pick: (p) => { click(p.doc, p.box().querySelector('.player-av-row')); p.runTimers(); },
  };
  for (const [name, close] of Object.entries(ways)) {
    const p = load();
    const before = p.marked();
    p.chooser.openLanguages(p.trigger, false);
    await settle();
    const open = { marked: p.marked(), shown: !!p.box() };
    close(p);
    await settle();
    out[name] = { before, open, after: p.marked(), closed: !p.box() };
  }
  // A chooser holds a page-wide click listener only while its sheet is open: titles come and go.
  const q = load();
  const heard = () => (q.doc.listeners.click || []).length;
  const idle = heard();
  q.chooser.openLanguages(q.trigger, false);
  await settle();
  const open = heard();
  click(q.doc, q.box().querySelector('[data-av-close]'));
  await settle();
  out.listeners = { idle, open, closed: heard() };
  return out;
}

main().then((out) => process.stdout.write(JSON.stringify(out))).catch((err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
