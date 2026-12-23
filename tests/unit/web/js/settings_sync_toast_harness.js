// Runs Sync now against the fake DOM and prints how long each toast it raises is asked to stay.
// With a second argument, prints what became of the button and the message instead.
// Usage: node settings_sync_toast_harness.js <json reply> [covered|closed|left|profile|shut]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

// The fake DOM has no removeChild.
Node.prototype.removeChild = function (c) { c.remove(); return c; };

const SRC = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings/integrations.js');

(async () => {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const toasts = [];
  const how = process.argv[3];
  const seen = { scrolled: 0, dismissed: 0 };
  // The view of the pane that is open; a sync pressed in Settings may answer elsewhere.
  let view = how === 'profile' || how === 'shut' ? 'profile' : 'settings';
  if (how === 'profile' || how === 'shut') doc.documentElement.classList.add('has-you');
  // The message stands at the foot of a phone's screen, and the button under it or above.
  const box = (top, bottom) => () => ({ top, bottom, left: 0, right: 390 });
  const raise = (kind) => (message, opts) => {
    toasts.push({ kind: (opts || {}).variant || kind, message, duration: (opts || {}).duration || null, stays: typeof (opts || {}).close === 'function' });
    return { getBoundingClientRect: box(700, 830) };
  };
  const ctx = {
    document: doc, console, Promise,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: () => 0, clearTimeout: () => {}, addEventListener: () => {},
    matchMedia: () => ({ matches: false }),
    UIFeedback: { toast: raise('toast'), success: raise('success'), error: (message) => raise('error')(message), dismiss: () => { seen.dismissed += 1; } },
    MM: {
      api: { post: () => (/^reject/.test(JSON.parse(process.argv[2])) ? Promise.reject(JSON.parse(process.argv[2]) === 'reject429' ? { status: 429 } : {}) : Promise.resolve(JSON.parse(process.argv[2]))), get: () => Promise.resolve({}), messageOf: (e, w) => w },
      dom: { focusStillIn: () => false },
      settings: { rows: {}, savebar: { isEdited: () => false } },
      you: { shown: (group) => how !== 'closed' && group === view },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(SRC, 'utf8'), ctx);
  const btn = doc.body.appendChild(build(doc, ['button', { id: 'btn-sync-library' }, 'Sync now']));
  ctx.MM.settings.integrations.init();
  btn.getBoundingClientRect = how === 'covered' ? box(720, 764) : box(300, 344);
  btn.scrollIntoView = () => { seen.scrolled += 1; };
  click(doc, btn);
  await settle();
  if (how === 'left') doc.dispatchEvent({ type: 'mm:you-hidden', detail: { group: 'settings' } });
  // It failed while Profile was open: on to Settings, at once or with the pane shut in between.
  if (how === 'shut') doc.documentElement.classList.remove('has-you');
  if (how === 'profile' || how === 'shut') {
    doc.dispatchEvent({ type: 'mm:you-hidden', detail: { group: 'profile' } });
    view = 'settings';
    doc.dispatchEvent({ type: 'mm:you-shown', detail: { group: 'settings' } });
  }
  console.log(JSON.stringify(how ? { ...seen, stays: toasts[toasts.length - 1].stays, said: toasts.length } : toasts));
})();
