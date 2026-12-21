// Drives TV.adapt (tv/adapt.js) through a script of steps and prints every decision it makes.
// Usage: node tv_adapt_harness.js '<json list of steps>'
// Steps: {start: adapt|null}, {restarted: true}, {speed: kbps}, {buffer: ahead_s},
//        {play: secs, ahead?, left?, seeking?, sample?, grow?, cap?}, {stall: ms, ahead?, seeking?}
// With sample, play also feeds buffer(ahead) each second; with grow, ahead starts at `ahead` and
// gains `grow` seconds per second up to `cap`.
// {net: {secs, delay, rate, seg, cap, skew?}} runs a segmented download as tv.js sees it, every 500 ms
//   (buffer() then tick(), stalls and the wait for the first segment included): after `delay` s
//   since the last start/restarted, a `seg` s segment lands each time `rate` x playback has
//   downloaded one, while less than `cap` s is buffered. It plays only with media buffered, says
//   it stalls 1.5 s after it stopped, and seeks until the first segment has played. Steps of net
//   in a row go on from where the last left off. With `skew`, the played time counts that many
//   seconds more each time the picture stops, as tv.js's wall-clock count can.
// play and stall tick once a second (a stall does not advance the played time). Prints
// [{at, what, to, kbps}...] with `at` the played seconds.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const win = { TV: {} };
win.window = win;
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../../src/mediaman/web/static/js/tv/adapt.js'), 'utf8'), win);
const A = win.TV.adapt;

let now = 0, played = 0, netT = 0, got = 0, acc = 0, movedAt = 0, ready = false, skew = 0;
const out = [];
const tick = (o) => {
  const d = A.tick({ now, played_s: played + skew, ahead_s: 10, stalled_ms: 0, seeking: false, left_s: 5000, ...o });
  if (d) out.push({ at: played, ...d });
};
for (const s of JSON.parse(process.argv[2])) {
  if ('start' in s) { played = got = skew = 0; netT = acc = 0; ready = false; A.start(s.start, now); }
  else if (s.restarted) { netT = acc = 0; got = played; ready = false; A.restarted(now); }
  else if ('speed' in s) A.speed(s.speed);
  else if ('buffer' in s) A.buffer(s.buffer, now);
  else if ('net' in s) {
    const n = s.net;
    for (let i = 0; i < n.secs * 2; i += 1) {
      now += 500; netT += 0.5;
      if (netT > n.delay) {
        acc += n.rate * 0.5;
        while (acc >= n.seg && got - played < n.cap) { got += n.seg; acc -= n.seg; }
        if (got - played >= n.cap) acc = Math.min(acc, n.seg);
      }
      if (got - played >= 0.5) { played += 0.5; movedAt = now; ready = true; }
      else if (ready && movedAt === now - 500) skew += n.skew || 0;
      const ahead = got - played;
      A.buffer(ahead, now);
      const still = ready ? now - movedAt : 0;
      tick({ ahead_s: ahead, stalled_ms: still > 1500 ? still : 0, seeking: !ready });
    }
  } else if ('play' in s) {
    for (let i = 0; i < s.play; i += 1) {
      now += 1000; played += 1;
      let ahead = s.ahead === undefined ? 10 : s.ahead;
      if (s.grow) ahead = Math.min(s.cap, ahead + s.grow * (i + 1));
      if (s.sample) A.buffer(ahead, now);
      tick({ ahead_s: ahead, left_s: s.left === undefined ? 5000 : s.left, seeking: !!s.seeking });
    }
  } else if ('stall' in s) {
    for (let ms = 1000; ms <= s.stall * 1000; ms += 1000) {
      now += 1000;
      tick({ stalled_ms: ms, ahead_s: s.ahead === undefined ? 0 : s.ahead, seeking: !!s.seeking });
    }
  }
}
process.stdout.write(JSON.stringify(out));
