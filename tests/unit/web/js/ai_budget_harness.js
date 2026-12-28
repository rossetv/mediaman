// Runs the real ai-budget.js with the notice in the page and prints what it did as JSON.
// Usage: node ai_budget_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument } = require('./fake_dom.js');

const SRC = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/ai-budget.js');

function run(settingsShown) {
  const doc = makeDocument();
  doc.readyState = 'complete';
  const data = doc.body.appendChild(doc.createElement('script'));
  data.setAttribute('id', 'ai-budget-notice');
  data.textContent = JSON.stringify({ line: 'Most of the budget is spent', level: 'near' });
  const toasts = [];
  const posts = [];
  const went = [];
  const ctx = {
    document: doc, Promise, JSON,
    setTimeout: (fn) => fn(),
    UIFeedback: { toast: (line, opts) => toasts.push({ line, action: opts.action && opts.action.label, click: opts.action && opts.action.onClick }) },
    MM: {
      api: { post: (u) => { posts.push(u); return Promise.resolve({}); } },
      you: { go: (p) => went.push(p), shown: (g) => settingsShown && g === 'settings' },
    },
  };
  ctx.window = ctx;
  vm.runInNewContext(fs.readFileSync(SRC, 'utf8'), ctx);
  toasts.forEach((t) => t.click());
  return { toasts, posts, went };
}

const scenarios = {
  async elsewhere() { return run(false); },
  async inSettings() { return run(true); },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
