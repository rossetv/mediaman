// A picture that freezes again each time its stream is loaded anew and comes, in tv_harness.js's
// fake TV, with the video holding nothing past where it stands (as when Plex stops sending) or
// a good while past it (as when the picture itself does not play on). Prints what the TV did, and
// what it says once the server keeps the play as failed, for the reason the TV gave.
// Usage: node --expose-internals tv_starved_harness.js <original|converted> <none|ahead>, or
// reloaded <error>
'use strict';
const { tv, ready, film } = require('./tv_harness');

const HEVC_TV = (type) => (/mpegurl/i.test(type) || /"(avc1\.64002A|hvc1\.1\.6\.L120\.90)"/.test(type) && /^video\/mp4/.test(type) ? 'probably' : '');

async function freezes(what, held) {
  const t = tv({ kept: 'old', can: HEVC_TV });
  t.answers.poll = () => ready({ play: t.now });
  t.answers.ask = { ok: true };
  t.now = film({ copied: what === 'original' ? 'hevc-mp4' : null });
  const past = held === 'ahead' ? 20 : 0.2;
  t.video.buffered = { length: 1, start: () => 0, end: () => t.video.currentTime + past };
  t.run();
  await t.step(50);
  t.video.fire('loadedmetadata');
  t.video.fire('playing');
  await t.step(3000);
  t.video.stuck = true;
  const from = t.paths('poll').length;
  let erredAt = null, waiting = null;
  for (let s = 0; s < 240 && erredAt === null; s += 1) {
    const src = t.video.attrs.src;
    await t.step(1000);
    if (t.video.attrs.src && t.video.attrs.src !== src) t.video.fire('loadedmetadata');
    if (t.video.gone) { t.video.gone = false; t.video.fire('loadedmetadata'); }
    if (s === 120) waiting = t.says();
    if (t.paths('poll').slice(from).some((c) => c.body.report && c.body.report.state === 'error')) erredAt = s;
  }
  let ended = null;
  if (erredAt !== null) {
    t.now = { ...t.now, state: 'failed', error: t.last('poll').body.report.error || 'tv', url: null };
    await t.step(1500);
    ended = t.says();
  }
  const asks = t.paths('ask').map((c) => c.body);
  return {
    asks: asks.map((a) => a.what), converted: asks.some((a) => a.decodes),
    erredAt, waiting, ended, kept: t.store['mm-tv-failed'] || null,
  };
}

// A TV page opened anew on a play the server keeps as given up on, for `error`.
async function reloaded(error) {
  const t = tv({ kept: 'old', can: HEVC_TV });
  t.now = film({ state: 'failed', error, url: null });
  t.answers.poll = () => ready({ play: t.now });
  t.run();
  await t.step(1500);
  return { says: t.says() };
}

(process.argv[2] === 'reloaded' ? reloaded(process.argv[3]) : freezes(process.argv[2], process.argv[3])).then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
