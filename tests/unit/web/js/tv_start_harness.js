// tv.js in tv_harness.js's fake TV: a stream that never starts, a picture hls.js fails to decode,
// and a step back or on held down. Prints what the TV did.
// Usage: node --expose-internals tv_start_harness.js <scenario> [arg]
'use strict';
const { tv, ready, film, SCREENS, OK, RIGHT, BACK } = require('./tv_harness');

const STOP = 413;
const HLS_ONLY = (type) => (/mpegurl/i.test(type) ? '' : 'probably');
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
  // Play now on the next episode's card, then Back before the next episode has started.
  async stopBetweenEpisodes() {
    const t = await stuck(false);
    t.now = film({ state: 'upnext', url: null, upnext_in_s: 9, next: { season: 1, episode: 5, title: 'Windfall' } });
    await t.step(1500);
    t.answers.ask = (call) => {
      if (call.body.what === 'stop') t.now = null;
      else t.now = film({ play_id: 'p2', state: 'starting', url: null });
      return { ok: true };
    };
    t.answers.poll = () => ready({ play: t.now });
    t.key(RIGHT);
    await t.step(100);
    t.key(OK);
    await t.step(300);
    const starting = t.says();
    t.key(BACK);
    await t.step(300);
    return { starting, asks: asks(t) };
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
  // A converted film hls.js plays fails to decode, again a moment later, and, `more`, again.
  async mediaError(more) {
    const t = tv({ kept: 'old', can: HLS_ONLY });
    const made = [];
    class Hls {
      constructor(config) { this.config = config; this.on_ = {}; this.calls = []; made.push(this); }
      on(e, fn) { this.on_[e] = fn; }
      loadSource() {}
      attachMedia(v) { v.attrs.src = 'blob:hls'; t.win.setTimeout(() => this.on_.parsed && this.on_.parsed('parsed', {}), 10); }
      destroy() {}
      recoverMediaError() { this.calls.push('recover@' + Math.round(this.config.startPosition)); }
      swapAudioCodec() { this.calls.push('swap'); }
      fail() { this.on_.error('error', { fatal: true, type: 'media' }); }
    }
    Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
    Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
    t.win.Hls = Hls;
    t.win.MediaSource = { isTypeSupported: () => true };
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ start_s: 100, copied: null });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    const at = Math.round(t.video.time);
    made[0].fail();
    // Detached and attached again, the video is empty and paused till its metadata comes back.
    t.video.paused = true;
    t.video.calls.length = 0;
    await t.step(1500);
    t.video.fire('pause');
    t.video.fire('loadedmetadata');
    const resumed = t.video.calls.includes('play');
    await t.step(1500);
    made[0].fail();
    await t.step(1500);
    // Mends that cure nothing are followed by the stream loaded anew, before any error page.
    if (more) {
      t.video.fire('loadedmetadata');
      await t.step(500);
      made[0].fail();
      await t.step(5000);
    }
    const reports = t.paths('poll').map((c) => c.body.report).filter(Boolean).map((r) => r.state);
    return { at, calls: made[0].calls, streams: made.length, resumed, asks: asks(t), errors: t.errors, reports, config: made[0].config };
  },
  // A film picked up after a restart, on a page opened again, whose stream never plays: asked for
  // again rather than given up on.
  async slowPickUp() {
    const t = tv({ kept: 'old' });
    t.store['mm-tv-resume'] = JSON.stringify({ ticket: 'ticket-p1', id: 'p1', boot: 'a', title: 'Glass Orchard', paused: false });
    t.store['mm-tv-place'] = 'p1 1500';
    t.now = null;
    t.answers.poll = () => ready({ boot: 'b', play: t.now, resume: t.now ? 'ticket-' + t.now.play_id : null });
    let n = 1;
    t.answers.ask = () => { n += 1; t.now = film({ play_id: 'p' + n, state: 'loading', start_s: 1500 }); return { ok: true }; };
    t.video.stuck = true;
    t.run();
    let starting = '';
    for (let s = 0; s < 400; s += 1) {
      await t.step(1000);
      if (s === 5) starting = t.says();
    }
    const states = t.paths('poll').map((c) => c.body.report).filter(Boolean).map((r) => r.state);
    return { starting, asks: asks(t), errors: states.filter((s) => s === 'error').length, says: t.says(), buttons: buttonsOf(t) };
  },
  // Stop is not answered, and Back is pressed over the paused film it leaves.
  // `crash`: mediaman answers it in bare words of a crash.
  async stopUnanswered(crash) {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: t.now });
    t.now = film();
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(3000);
    t.answers.ask = crash ? [500, 'Internal Server Error'] : [0, null];
    t.key(STOP);
    await t.step(12000);
    const said = t.says();
    t.answers.ask = () => { t.now = null; return { ok: true }; };
    t.key(BACK);
    await t.step(2000);
    return { said, asks: asks(t), then: t.says() };
  },
  // The stream ends of itself at `at`, of a film 2880 s long.
  async endsAt(at) {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ start_s: Number(at) - 5 });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    t.video.time = Number(at);
    t.video.paused = t.video.ended = true;
    t.video.fire('ended');
    await t.step(8000);
    const states = t.paths('poll').map((c) => c.body.report).filter(Boolean).map((r) => r.state);
    return { states, loads: t.video.calls.filter((c) => c === 'play').length };
  },
  // Right held down for three seconds with the controls away, its repeats as a remote sends them.
  async heldStep() {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: t.now });
    t.now = film({ start_s: 600 });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(6000);
    const from = Math.round(t.video.time);
    const seeks = t.video.sets.length;
    const shown = [];
    t.key(RIGHT);
    for (let i = 0; i < 30; i += 1) {
      await t.step(100);
      t.win.document.onkeydown({ keyCode: RIGHT, repeat: true, preventDefault() {} });
      if (i % 10 === 9) shown.push(t.text('el'));
    }
    const whileHeld = t.video.sets.slice(seeks);
    await t.step(1500);
    return { from, whileHeld, after: t.video.sets.slice(seeks), shown, at: Math.round(t.video.time) };
  },
};

if (require.main === module) {
  SCENARIOS[process.argv[2]](...process.argv.slice(3)).then((out) => {
    process.stdout.write(JSON.stringify(out));
  }, (e) => { console.error(e); process.exit(1); });
}
