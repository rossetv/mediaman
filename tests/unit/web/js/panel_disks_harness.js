// Runs panel/disks.js against made-up answers of the storage figures.
// Usage: node panel_disks_harness.js <scenario> [json]
'use strict';
const { world, run } = require('./panel_shared_world.js');

/* *answers* are given one after another, the last over again. */
function page(answers, pool = null) {
  let n = 0;
  const w = world({
    routes: (method, url) => {
      if (url === '/api/disks') return pool;
      return url === '/api/dashboard/stats' ? answers[Math.min(n++, answers.length - 1)] : null;
    },
    scripts: ['panel/save.js', 'panel/disks.js'],
  });
  w.disks = w.ctx.MM.panel.disks;
  w.asks = () => w.sent('GET', '/api/dashboard/stats').length;
  w.read = async () => { w.disks.read(); await w.advance(); };
  return w;
}

const bar = (node) => ({
  label: node.getAttribute('aria-label'),
  parts: node.querySelectorAll('i').map((i) => [i.className, Math.round(parseFloat(i.style.width))]),
});

const scenarios = {
  async look({ answer, of = [] }) {
    const w = page([answer]);
    await w.read();
    const data = w.disks.data();
    const disks = data ? data.storage.disks : [];
    return {
      troubles: w.disks.troubles(),
      order: w.disks.list().map((d) => d.key),
      near: disks.map((d) => w.disks.near(d)),
      fits: disks.map((d) => w.disks.fits(d)),
      bars: disks.map((d) => bar(w.disks.bar(d))),
      kinds: disks.map((d) => w.disks.kinds(d)),
      holding: w.disks.holding(),
      of: of.map((folder) => { const d = w.disks.of(folder); return d && d.key; }),
      events: w.events,
    };
  },

  // The clock running: how many asks there were after each wait, and what was told.
  async follow({ answers, waits, shut }) {
    const w = page(answers);
    await w.read();
    const asks = [w.asks()];
    if (shut) w.doc.documentElement.classList.remove('has-you');
    for (const ms of waits) {
      await w.advance(ms);
      asks.push(w.asks());
    }
    let shown = null;
    if (shut) {
      w.doc.documentElement.classList.add('has-you');
      w.emit('mm:you-shown');
      await w.advance();
      shown = w.asks();
    }
    return { asks, shown, events: w.events.map((e) => e[1].failed) };
  },

  async saved({ answer, keys }) {
    const w = page([answer]);
    w.emit('mm:saved', { keys });
    await w.advance();
    const unread = w.asks();
    await w.read();
    w.emit('mm:saved', { keys });
    await w.advance();
    return { unread, asks: w.asks() };
  },

  // A disk read, then unreadable.
  async lost({ answers }) {
    const w = page(answers);
    await w.advance(5000);
    await w.read();
    w.disks.again();
    await w.advance();
    const disk = w.disks.data().storage.disks[0];
    return { last: w.disks.last(disk), readable: disk.readable, never: w.disks.last({ folders: ['/elsewhere'] }) };
  },

  async speeds({ figures }) {
    const w = page([{ fail: 500 }]);
    return figures.map((speed) => w.disks.speed({ speed }).replace(/\u00a0/g, ' '));
  },

  // The sentence over the cards, by the list of disks.
  async way({ disks, tiers }) {
    const w = page([{ fail: 500 }], { disks, tiers });
    await w.read();
    return w.disks.way();
  },

  async sizes({ bytes }) {
    const w = page([{ fail: 500 }]);
    return bytes.map((n) => w.disks.size(n));
  },
};

run(scenarios);
