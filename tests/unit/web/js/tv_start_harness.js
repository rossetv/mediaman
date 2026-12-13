// tv.js in tv_harness.js's fake TV: a stream that never starts.
// Prints what the TV did.
// Usage: node --expose-internals tv_start_harness.js <scenario> [arg]
'use strict';
const { tv, ready, film, SCREENS, OK, BACK } = require('./tv_harness');

const STOP = 413;
const buttonsOf = (t) => [...t.html().matchAll(/id="b\d">(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, ''));
const asks = (t) => t.paths('ask').map((c) => c.body.what);

// A film whose stream is loaded and never plays: no picture ever comes. `inApp`: started from the app.
async function stuck(inApp) {
  const t = inApp ? tv({ kept: 'tok', app: { script: SCREENS } }) : tv({ kept: 'old' });
  t.answers.poll = () => ready({ play: t.now });
  if (inApp) t.answers['app/home'] = { rows: [] };
  t.answers.ask = (call) => { if (call.body.what === 'stop') t.now = null; return { ok: true }; };
  t.now = film();
  t.video.stuck = true;
  t.run();
  await t.step(3000);
  return t;
}

const SCENARIOS = {
  // Back, or the remote's Stop, while it says it is starting.
  async stopWhileStarting(how) {
    const t = await stuck(how === 'app');
    const starting = t.says();
    if (how === 'stop') t.key(STOP); else t.key(BACK);
    await t.step(2000);
    return { starting, asks: asks(t), then: t.says() };
  },
  // Left waiting: what the page offers as the wait goes on, and OK on it.
  async slowStart() {
    const t = await stuck(false);
    await t.step(5000);
    const early = { says: t.says(), buttons: buttonsOf(t) };
    await t.step(15000);
    const late = { says: t.says(), buttons: buttonsOf(t) };
    t.key(OK);
    await t.step(2000);
    return { early, late, asks: asks(t) };
  },
  // Never pressed: it gives up by itself, and says it didn't start once the server keeps it failed.
  async neverStarts() {
    const t = await stuck(false);
    const errorAt = () => t.paths('poll').findIndex((c) => c.body.report && c.body.report.state === 'error');
    let gaveUp = null;
    for (let s = 3; s <= 240 && gaveUp === null; s += 1) {
      await t.step(1000);
      if (errorAt() >= 0) gaveUp = s;
    }
    const report = gaveUp === null ? null : t.paths('poll')[errorAt()].body.report;
    if (report) t.now = film({ state: 'failed', error: report.error || 'tv', url: null });
    await t.step(1500);
    return { gaveUp, error: report && report.error, says: t.says(), buttons: buttonsOf(t) };
  },
};

if (require.main === module) {
  SCENARIOS[process.argv[2]](...process.argv.slice(3)).then((out) => {
    process.stdout.write(JSON.stringify(out));
  }, (e) => { console.error(e); process.exit(1); });
}
