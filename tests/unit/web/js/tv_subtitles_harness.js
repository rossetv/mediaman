// Runs the real tv.js in a browser that draws text tracks, with a play whose subtitle the server
// left out of the picture, and prints one scenario's outcome as JSON.
// Usage: node --expose-internals tv_subtitles_harness.js <scenario>
'use strict';
const { tv, ready, film } = require('./tv_harness');

const DRAWN = {
  subtitle: '31', subtitle_burned: false, subtitle_window_s: 300, start_s: 100,
  subtitle_tracks: [{ id: '31', label: 'English', language: 'en' }],
};
// Each window holds one cue, a second after its start, in the title's own time.
const stamp = (s) => new Date(s * 1000).toISOString().slice(11, 23);
const windowOf = (from) => `WEBVTT\n\n${stamp(from + 1)} --> ${stamp(from + 3)}\nAt ${from}.\n\n`;
const asked = (t) => t.sent.filter((c) => /\.vtt/.test(c.path)).map((c) => c.path);

async function playing(more, vtt = (call) => [200, windowOf(Number(call.path.split('from=')[1]))]) {
  const t = tv({ kept: 'old', cues: true });
  t.answers.poll = () => ready({ play: t.now });
  t.answers.ask = { ok: true };
  t.answers.vtt = vtt;
  t.now = film({ ...DRAWN, ...more });
  t.run();
  await t.step(50);
  t.video.fire('loadedmetadata');
  t.video.fire('playing');
  await t.step(600);
  return t;
}

const track = (t) => t.video.tracks[0] || null;

const scenarios = {
  // Plays, then is sent far ahead.
  async windows() {
    const t = await playing({});
    const first = asked(t);
    const cues = track(t).cues.map((c) => [c.startTime, c.text]);
    t.video.time = 2000;
    t.video.fire('seeking');
    await t.step(100);
    return {
      // Polls tell what the TV decodes only as it changes: the last that told it.
      told: t.paths('poll').filter((c) => c.body.decodes).pop().body.decodes.text_subtitles,
      first, cues, mode: track(t).mode, label: track(t).label,
      after: asked(t).slice(first.length),
      count: track(t).cues.length,
    };
  },
  // Busy once, then given.
  async busy() {
    let tries = 0;
    const t = await playing({}, (call) => {
      tries += 1;
      return tries === 1 ? [503, null, '2'] : [200, windowOf(Number(call.path.split('from=')[1]))];
    });
    const soon = asked(t).length;
    await t.step(2500);
    return { soon, later: asked(t), count: track(t).cues.length };
  },
  // The server could not read it: the play is asked for again, which burns it in.
  async unreadable() {
    const t = await playing({}, () => [422, { ok: false, error: 'subtitle_unreadable' }]);
    return { asks: t.paths('ask').map((c) => c.body), mode: track(t).mode, vtt: asked(t).length };
  },
  // The play goes on with another subtitle of its stream, then with none: the video is not loaded
  // again, and the track drawn is the one the poll says.
  async swapped() {
    const t = await playing({ subtitle_tracks: [...DRAWN.subtitle_tracks, { id: '32', label: 'Français', language: 'fr' }] });
    let loads = 0;
    const load = t.video.load;
    t.video.load = function () { loads += 1; return load.call(this); };
    const before = asked(t).length;
    t.now = { ...t.now, subtitle: '32', subtitle_window_s: null };
    await t.step(1500);
    const other = { asked: asked(t).slice(before), shown: t.video.tracks.map((k) => [k.label, k.mode]) };
    t.now = { ...t.now, subtitle: null, subtitle_window_s: null };
    await t.step(1500);
    return { loads, other, off: t.video.tracks.map((k) => [k.label, k.mode]) };
  },
  // Burned in, or a server that says nothing of it: nothing is drawn.
  async burned(how) {
    const t = await playing(how === 'old' ? { subtitle_burned: undefined } : { subtitle_burned: true });
    return { vtt: asked(t).length, tracks: t.video.tracks.length };
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (e) => { console.error(e); process.exit(1); });
