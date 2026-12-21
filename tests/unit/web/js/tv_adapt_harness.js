// Drives TV.adapt (tv/adapt.js) through a script of steps and prints every decision it makes.
// Usage: node tv_adapt_harness.js '<json list of steps>'
// Steps: {start: adapt|null}, {restarted: true}, {speed: kbps} (as hls.js does; 0 for none yet),
//        {play: secs, ahead?, left?, seeking?, paused?, grow?, cap?, buffered?},
//        {stall: secs, ahead?, left?, seeking?}, {stutter: secs, freeze, ahead?}, {seek: secs},
//        {storage: {key: value}|'throw', readonly?}, {stored: true}
// play, stall and stutter tick once a second. play moves the picture a second each (none when
// paused), stall none, stutter 1 - freeze of a second with no stall said; with grow, ahead starts
// at `ahead` and gains `grow` seconds per second up to `cap`; with buffered, ahead is what the
// stream holds up to that media time. seek jumps the picture and restarts. storage replaces the
// TV's storage (empty to begin with; 'throw' fails every use; readonly fails only writes, while
// it can still remove); stored prints what it holds.
// {answers: 'accept'|'refuse'|'final'|'none'} is what the server says to each 'down' or 'up' the
// moment it is asked (accepted by default; refuse: a timeout, 429 or 5xx; final: not_adapting);
// {accept: 'down'|'up'} says the server took one later, as an answer that lands after the restart.
// {net: {secs, delay, rate, seg, cap}} runs a segmented download as tv.js sees it, every 500 ms
//   (stalls and the wait for the first segment included): after `delay` s since the last
//   start/restarted, a `seg` s segment lands each time `rate` x playback has downloaded one, while
//   less than `cap` s is buffered. It plays only with media buffered, says it stalls 1.5 s after
//   it stopped, and seeks until the first segment has played. Steps of net in a row go on from
//   where the last left off.
// Prints [{at, what, to, kbps}...] with `at` the played seconds.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const KEY = 'mediaman.tv.upAfter';
const fake = (data) => ({
  getItem: (k) => (k in data ? data[k] : null),
  setItem: (k, v) => { data[k] = String(v); },
  removeItem: (k) => { delete data[k]; },
  data,
});
const denied = () => { throw new Error('denied'); };
const broken = { getItem: denied, setItem: denied, removeItem: denied };
const win = { TV: {}, localStorage: fake({}) };
win.window = win;
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../../src/mediaman/web/static/js/tv/adapt.js'), 'utf8'), win);
const A = win.TV.adapt;

let answers = 'accept';
let now = 0, played = 0, media = 0, netT = 0, got = 0, acc = 0, movedAt = 0, ready = false;
const out = [];
const tick = (o) => {
  const d = A.tick({
    now, played_s: played, media_s: media, ahead_s: 10, stalled_ms: 0, seeking: false, paused: false, left_s: 5000, ...o,
  });
  if (!d) return;
  out.push({ at: played, ...d });
  if (d.what === 'proven' || answers === 'none') return;
  if (answers === 'accept') A.accepted(d.what);
  else A.refused(d.what, now, answers === 'final');
};
for (const s of JSON.parse(process.argv[2])) {
  if ('start' in s) { played = got = media = 0; netT = acc = 0; ready = false; A.start(s.start, now); }
  else if ('answers' in s) answers = s.answers;
  else if ('accept' in s) A.accepted(s.accept);
  else if (s.restarted) { netT = acc = 0; got = media; ready = false; A.restarted(now); }
  else if ('speed' in s) A.speed(s.speed);
  else if ('storage' in s) {
    win.localStorage = s.storage === 'throw' ? broken : fake(s.storage);
    if (s.readonly) win.localStorage.setItem = () => { throw new Error('full'); };
  }
  else if (s.stored) out.push({ at: played, what: 'stored', to: win.localStorage.data ? win.localStorage.data[KEY] || null : null });
  else if ('seek' in s) { media += s.seek; A.restarted(now); }
  else if ('net' in s) {
    const n = s.net;
    for (let i = 0; i < n.secs * 2; i += 1) {
      now += 500; netT += 0.5;
      if (netT > n.delay) {
        acc += n.rate * 0.5;
        while (acc >= n.seg && got - media < n.cap) { got += n.seg; acc -= n.seg; }
        if (got - media >= n.cap) acc = Math.min(acc, n.seg);
      }
      if (got - media >= 0.5) { media += 0.5; played += 0.5; movedAt = now; ready = true; }
      const still = ready ? now - movedAt : 0;
      tick({ ahead_s: got - media, stalled_ms: still > 1500 ? still : 0, seeking: !ready });
    }
  } else if ('play' in s) {
    for (let i = 0; i < s.play; i += 1) {
      now += 1000;
      if (!s.paused) { played += 1; media += 1; }
      let ahead = s.ahead === undefined ? 10 : s.ahead;
      if (s.grow) ahead = Math.min(s.cap, ahead + s.grow * (i + 1));
      if (s.buffered !== undefined) ahead = Math.max(0, s.buffered - media);
      tick({ ahead_s: ahead, left_s: s.left === undefined ? 5000 : s.left, seeking: !!s.seeking, paused: !!s.paused });
    }
  } else if ('stutter' in s) {
    for (let i = 0; i < s.stutter; i += 1) {
      now += 1000; played += 1; media += 1 - s.freeze;
      tick({ ahead_s: s.ahead === undefined ? 0.5 : s.ahead });
    }
  } else if ('stall' in s) {
    for (let ms = 1000; ms <= s.stall * 1000; ms += 1000) {
      now += 1000;
      tick({
        stalled_ms: ms, ahead_s: s.ahead === undefined ? 0 : s.ahead, left_s: s.left === undefined ? 5000 : s.left, seeking: !!s.seeking,
      });
    }
  }
}
process.stdout.write(JSON.stringify(out));
