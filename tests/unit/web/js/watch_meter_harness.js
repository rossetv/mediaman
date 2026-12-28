// Runs watch/meter.js against made-up answers of the storage figures.
// Usage: node watch_meter_harness.js <scenario> <json>
'use strict';
const { world, run } = require('./panel_shared_world.js');
const { Node } = require('./fake_dom.js');

Object.defineProperty(Node.prototype, 'lastChild', { get() { return this.childNodes[this.childNodes.length - 1] || null; } });

const scenarios = {
  // The answers come one after another, the last over again; null is no answer at all.
  async read({ answers, waits = [] }) {
    let n = 0;
    const w = world({
      routes: (method, url) => {
        if (url !== '/api/dashboard/stats') return null;
        return answers[Math.min(n++, answers.length - 1)] || { silent: true };
      },
    });
    const meter = w.build(['button', { class: 'space-meter', 'aria-busy': 'true' }]);
    w.ctx.matchMedia = () => ({ matches: true });
    w.ctx.document.readyState = 'complete';
    require('vm').runInContext(require('fs').readFileSync(
      require('path').resolve(__dirname, '../../../../src/mediaman/web/static/js/watch/meter.js'), 'utf8'), w.ctx);
    const seen = [];
    const look = () => seen.push({
      busy: meter.getAttribute('aria-busy'), text: meter.textContent.replace(/\u00a0/g, ' '),
      label: (meter.getAttribute('aria-label') || '').replace(/\u00a0/g, ' '), cls: meter.className,
      asks: w.sent('GET', '/api/dashboard/stats').length,
    });
    await w.advance();
    look();
    for (const ms of waits) {
      await w.advance(ms);
      look();
    }
    return seen;
  },
};

run(scenarios);
