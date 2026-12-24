'use strict';
/* Runs core/reach.js in *window*, giving it what a harness's window lacks. *up()* says whether the
   light ask of /healthz is answered; without it, it is. With *atOnce* the answer comes within the ask,
   for a clock that is moved with no pause for promises. What it returns says, for a harness with
   an MM.api of its own, that mediaman is lost, or is back. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const source = fs.readFileSync(path.join(__dirname, '../../../../src/mediaman/web/static/js/core/reach.js'), 'utf8');

module.exports = (window, up = () => true, atOnce = false) => {
  const bare = {
    document: { hidden: false, addEventListener() {} }, navigator: { onLine: true }, addEventListener() {},
    // Of a real clock, none keeps the harness from ending.
    setTimeout: (fn, ms) => { const t = setTimeout(fn, ms); t.unref(); return t; },
    clearTimeout: (t) => clearTimeout(t),
    AbortController, Blob, console,
    XMLHttpRequest: class {
      open() {}
      send() {
        const answer = () => {
          if (this.gone) return;
          const ok = up();
          if (ok === null) return; // never answered
          Object.assign(this, ok ? { status: 200, responseText: '{"status":"ok"}' } : { status: 502, responseText: '<html>' });
          this.onload();
        };
        if (atOnce) answer(); else Promise.resolve().then(answer);
      }
      abort() { this.gone = true; }
    },
  };
  if (!window.window) window.window = window;
  [window, window.window].forEach((w) => Object.keys(bare).forEach((name) => { if (!(name in w)) w[name] = bare[name]; }));
  vm.runInNewContext(source, window);
  const real = window.window.MM.reach;
  const told = [];
  const watch = real.watch;
  real.watch = (fn) => { told.push(fn); return watch(fn); };
  return (lost) => { real.lost = () => lost; told.forEach((fn) => fn()); };
};
