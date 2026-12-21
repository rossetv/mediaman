// Drives TV.adapt (tv/adapt.js) through a script of steps and prints every decision it makes.
// Usage: node tv_adapt_harness.js '<json list of steps>'
// Steps: {start: adapt|null}, {restarted: true}, {speed: kbps}, {buffer: ahead_s},
//        {play: secs, ahead?, left?, seeking?}, {stall: ms, ahead?, seeking?}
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

let now = 0, played = 0;
const out = [];
const tick = (o) => {
  const d = A.tick({ now, played_s: played, ahead_s: 10, stalled_ms: 0, seeking: false, left_s: 5000, ...o });
  if (d) out.push({ at: played, ...d });
};
for (const s of JSON.parse(process.argv[2])) {
  if ('start' in s) { played = 0; A.start(s.start, now); }
  else if (s.restarted) A.restarted(now);
  else if ('speed' in s) A.speed(s.speed);
  else if ('buffer' in s) A.buffer(s.buffer, now);
  else if ('play' in s) {
    for (let i = 0; i < s.play; i += 1) {
      now += 1000; played += 1;
      tick({ ahead_s: s.ahead === undefined ? 10 : s.ahead, left_s: s.left === undefined ? 5000 : s.left, seeking: !!s.seeking });
    }
  } else if ('stall' in s) {
    for (let ms = 1000; ms <= s.stall * 1000; ms += 1000) {
      now += 1000;
      tick({ stalled_ms: ms, ahead_s: s.ahead === undefined ? 0 : s.ahead, seeking: !!s.seeking });
    }
  }
}
process.stdout.write(JSON.stringify(out));
