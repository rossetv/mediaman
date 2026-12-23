// Scenarios for the title overlay that follow the page: a refused lookup and a downloader slow to
// answer. It borrows the page builder of watch_detail_harness.js.
// Usage: node watch_detail_follow_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, 'watch_detail_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, openCard, primary, click, MOVIE_DL, APIError, settle, nowOf, onItsWay };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, openCard, primary, click, MOVIE_DL, APIError, settle, nowOf, onItsWay } = mod.exports;

const REF = 'tmdb-movie-77';
const withDownload = (over) => Object.assign({}, MOVIE_DL, { download: Object.assign({}, MOVIE_DL.download, over) });

const scenarios = {
  // The lookups refused: the box says so in its own words, not that something broke.
  async tooMany() {
    const p = load({ routes: { ['/api/watch/title/' + REF]: new APIError(429, 'too_many_requests') } });
    p.run();
    await openCard(p, REF);
    return { why: p.text('.ttl__failed-why'), retry: !!p.q('.ttl__failed-actions .watch-btn--grey') };
  },

  // A press in Downloads, then one of the title's own.
  async pressedInDownloads() {
    let nows = 0;
    const d = Object.assign(withDownload({ answered: true }), { now: nowOf({ item: onItsWay('queued') }) });
    const p = load({ routes: {
      ['/api/watch/title/' + REF + '/now']: () => { nows++; return Promise.resolve(nowOf({ item: onItsWay('downloading') })); },
      ['/api/watch/title/' + REF]: () => Promise.resolve(JSON.parse(JSON.stringify(d))),
    } });
    p.run();
    await openCard(p, REF);
    const heard = [];
    p.doc.addEventListener('mediaman:poll:now', (e) => heard.push(e.detail.by));
    const before = [primary(p).text, nows];
    p.doc.dispatchEvent({ type: 'mediaman:poll:now', detail: { by: 'panel' } });
    await settle();
    const after = nows;
    heard.length = 0;
    p.ctx.MM.title.page.refresh();
    await settle();
    return { before, after, heard, own: nows - after };
  },

  // The downloader slow to answer: nothing to press until it has, however many asks that takes.
  async arrSlow() {
    let asks = 0;
    const answers = [withDownload({ answered: false }), withDownload({ answered: false }),
      Object.assign(withDownload({ answered: true }), { now: nowOf({ item: onItsWay('queued') }) })];
    const p = load({ routes: { ['/api/watch/title/' + REF]: () => Promise.resolve(JSON.parse(JSON.stringify(answers[Math.min(asks++, 2)]))) } });
    p.run();
    await openCard(p, REF);
    const out = { first: primary(p), waits: p.timers.filter((t) => t.fn).map((t) => t.ms) };
    const run = async () => { const due = p.timers.splice(0); due.forEach((t) => t.fn && t.fn()); await settle(); };
    await run();
    out.second = primary(p);
    out.waitsThen = p.timers.filter((t) => t.fn).map((t) => t.ms);
    await run();
    out.third = primary(p);
    out.asks = asks;
    return out;
  },

  // It never answers: the asks stop after a few, and Get is offered, whose press says what fails.
  async arrSilent() {
    let asks = 0;
    const p = load({ admin: true, routes: { ['/api/watch/title/' + REF]: () => { asks++; return Promise.resolve(JSON.parse(JSON.stringify(withDownload({ state: null, answered: false })))); } },
      posted: { '/api/search/download': new APIError(502, 'arr_failed', 'Radarr did not answer') } });
    p.run();
    await openCard(p, REF);
    const step = async () => { const due = p.timers.splice(0); due.forEach((t) => t.fn && t.fn()); await settle(); };
    for (let i = 0; i < 2; i++) await step();
    const out = { beforeLast: primary(p) };
    for (let i = 0; i < 6; i++) await step();
    Object.assign(out, { asks, primary: primary(p) });
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return Object.assign(out, { posts: p.posts.map((x) => x.url), error: p.text('.ttl__error') });
  },
};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}).catch((err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
