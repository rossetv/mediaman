// Runs the real setup-checklist.js on the fake DOM and prints what the card shows as JSON.
// Usage: node setup_checklist_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

async function run(answer) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['section', { 'data-setup-checklist': '', hidden: '' },
    ['span', { 'data-setup-count': '' }], ['progress', { 'data-setup-bar': '' }], ['ul', { 'data-setup-steps': '' }]]));
  const card = doc.querySelector('[data-setup-checklist]');
  const asked = [];
  const ctx = vm.createContext({
    document: doc,
    MM: { api: { get: (url) => { asked.push(url); return answer.error ? Promise.reject(answer) : Promise.resolve(answer); } } },
  });
  ctx.window = ctx;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings/setup-checklist.js'), 'utf8'), ctx);
  await settle();
  const bar = card.querySelector('[data-setup-bar]');
  const rows = card.querySelector('[data-setup-steps]').children.map((li) => ({
    text: li.querySelector('.setup-card-name').textContent,
    why: li.querySelector('.setup-card-why').textContent,
    link: (li.querySelector('a') || { getAttribute: () => null }).getAttribute('href'),
    done: li.className.includes('is-done'),
  }));
  return {
    asked, rows, hidden: card.hidden !== undefined ? card.hidden : card.hasAttribute('hidden'),
    count: card.querySelector('[data-setup-count]').textContent, bar: [bar.value, bar.max],
  };
}

const steps = (...states) => ['account', 'plex', 'libraries', 'apps', 'email', 'address']
  .map((name, i) => ({ name, state: states[i] || 'done' }));

const scenarios = {
  partly: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'skipped', 'todo', 'todo'), next: 'email', finished: false } }),
  finished: () => run({ ok: true, progress: { steps: steps(), next: null, finished: true } }),
  viewer: () => run({ ok: true, has_users: true }),
  failed: () => run({ error: true }),
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
