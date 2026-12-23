/* Runs static/js/activity.js with a server that answers as told, and prints what it did as JSON. */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.join(__dirname, '../../../../src/mediaman/web/static/js');

/* *answers*: what each read gets: {status, body}, or 'lost' for none. */
async function run(answers, act = () => {}) {
  const on = {};
  const seen = { reads: 0, failed: 0, drawn: [] };
  let shown = true;
  let waits = [];
  const was = { innerHTML: 'old', replaceWith: (node) => { was.innerHTML = node.innerHTML; seen.drawn.push(node.innerHTML); } };
  const reach = vm.createContext({ console, setTimeout, clearTimeout, Date, Math });
  reach.window = reach;
  reach.document = { addEventListener() {} };
  reach.addEventListener = () => {};
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/reach.js'), 'utf8'), reach);
  const ctx = {
    console,
    document: { addEventListener: (type, fn) => { on[type] = fn; }, querySelector: () => was, adoptNode: (n) => n },
    DOMParser: function () { this.parseFromString = (html) => ({ querySelector: () => (/^</.test(html) ? { innerHTML: html } : null) }); },
    fetch: () => {
      const got = answers[seen.reads++];
      if (got === 'lost') return Promise.reject(new TypeError('failed'));
      return Promise.resolve({ ok: got.status < 400, status: got.status, redirected: false, text: () => Promise.resolve(got.body) });
    },
    MM: {
      you: { shown: () => shown },
      reach: {
        none: reach.MM.reach.none,
        failed: () => { seen.failed += 1; },
        when: (fn, hold) => { const w = { fn, hold }; waits.push(w); return () => { waits = waits.filter((o) => o !== w); }; },
      },
    },
  };
  ctx.window = ctx;
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'activity.js'), 'utf8'), ctx);
  const settle = () => new Promise((done) => setTimeout(done, 5));
  const tell = (type) => on[type] && on[type]({ detail: { group: 'history' } });
  tell('mm:you-shown');
  await settle();
  act({ hide: () => { shown = false; tell('mm:you-hidden'); } });
  const back = waits.length;
  waits.splice(0).forEach((w) => w.fn(true));
  await settle();
  return { reads: seen.reads, failed: seen.failed, waited: back, drawn: seen.drawn };
}

(async () => {
  const page = { status: 200, body: '<new>' };
  console.log(JSON.stringify({
    lost: await run(['lost', page]),
    proxy: await run([{ status: 502, body: '<html>Bad gateway</html>' }, page]),
    own: await run([{ status: 503, body: '{"error":"busy"}' }, page]),
    broken: await run([{ status: 500, body: 'Internal Server Error' }, page]),
    hidden: await run(['lost', page], (pane) => pane.hide()),
  }));
})();
