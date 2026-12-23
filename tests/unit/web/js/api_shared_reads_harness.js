'use strict';
/* Runs core/api.js against reads that answer when told to, and prints how many requests each
   order of asking made. Usage: node api_shared_reads_harness.js */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const source = fs.readFileSync(path.join(__dirname, '../../../../src/mediaman/web/static/js/core/api.js'), 'utf8');

function load() {
  const sent = [];
  let clock = 1000;
  const window = {
    location: { href: 'http://x/', pathname: '/', search: '', hash: '' },
    addEventListener() {},
    fetch: (url, opts) => new Promise((resolve) => {
      sent.push({
        url, method: opts.method,
        answer: (status = 200) => resolve({ status, ok: status < 400, json: () => Promise.resolve({ n: sent.length }) }),
      });
    }),
  };
  require('./fake_reach')(Object.assign(window, { Date: { now: () => clock } }));
  vm.runInNewContext(source, window);
  const settle = () => new Promise((r) => setImmediate(r));
  return {
    api: window.MM.api, sent, settle,
    wait: (ms) => { clock += ms; },
    // Answers every request not yet answered.
    async answer(status) { sent.forEach((r) => r.answer(status)); await settle(); },
  };
}

const URL = '/api/dashboard/stats';
const recent = { recent: true };
const scenarios = {
  async joinsAReadUnderWay() {
    const p = load();
    const first = p.api.get(URL);
    const second = p.api.get(URL, recent);
    await p.answer();
    return [p.sent.length, (await first).n, (await second).n];
  },
  async aPlainReadJoinsOneAskedAsRecent() {
    const p = load();
    p.api.get(URL, recent);
    p.api.get(URL);
    return p.sent.length;
  },
  async plainReadsStayApart() {
    const p = load();
    p.api.get(URL);
    p.api.get(URL);
    return p.sent.length;
  },
  async takesAnAnswerOfMomentsAgoAndNoOlder() {
    const p = load();
    p.api.get(URL);
    await p.answer();
    p.wait(5000);
    p.api.get(URL, recent);
    await p.settle();
    const soon = p.sent.length;
    p.wait(6000);
    p.api.get(URL, recent);
    return [soon, p.sent.length];
  },
  async aPlainReadNeverTakesAnAnswerAlreadyIn() {
    const p = load();
    p.api.get(URL, recent);
    await p.answer();
    p.api.get(URL);
    return p.sent.length;
  },
  async keepsOnlySoMany() {
    const p = load();
    p.api.get(URL);
    for (let i = 0; i < 16; i += 1) p.api.get('/api/item/' + i);
    await p.answer();
    const read = p.sent.length;
    p.api.get('/api/item/15', recent); // still held
    const held = p.sent.length - read;
    p.api.get(URL, recent); // let go
    return [held, p.sent.length - read];
  },
  async asksAgainAfterAWrite() {
    const p = load();
    p.api.get(URL);
    await p.answer();
    p.api.post('/api/keep', {});
    await p.answer();
    p.api.get(URL, recent);
    return p.sent.length;
  },
  async aConnectionCheckLeavesTheReads() {
    const p = load();
    p.api.get(URL, recent);
    p.api.post('/api/settings/test/plex?auto=1');
    p.api.get(URL, recent);
    return p.sent.filter((r) => r.method === 'GET').length;
  },
  async asksAgainAfterAFailure() {
    const p = load();
    p.api.get(URL, recent).catch(() => {});
    await p.answer(500);
    p.api.get(URL, recent);
    return p.sent.length;
  },
};

(async () => {
  const out = {};
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run();
  process.stdout.write(JSON.stringify(out));
})();
