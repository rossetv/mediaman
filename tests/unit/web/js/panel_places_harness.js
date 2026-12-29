// Runs panel/places.js with the real MM.save, controls and disks against a made-up server.
// Usage: node panel_places_harness.js <scenario> [json]
'use strict';
const { world, run, clone } = require('./panel_shared_world.js');

const PLEX = [
  { id: '1', title: 'Films', folders: ['/data/films'], folders_here: ['/media/films'] },
  { id: '2', title: 'TV', folders: ['/media/tv'] },
];
const DISK = { key: 'd', path: '/media', folders: ['/media/films', '/media/tv'], readable: true, total_bytes: 8 * 2 ** 40, free_bytes: 2 * 2 ** 40, stays_bytes: 2 ** 40, reclaimable_bytes: 2 ** 40 };
const USAGE = { total_bytes: 2 ** 40, free_bytes: 2 ** 39, deletable: {} };
const NOTHING = { known: true, count: 0, bytes: 0, titles: [], today: { count: 0 } };

function page({ stored, plex, usage = USAGE, wouldGo = NOTHING, disks = [DISK] } = {}) {
  const w = world({
    stored: stored || { plex_libraries: ['1'], disk_thresholds: { 1: { path: '/media/films' } } },
    routes: (method, url) => {
      if (url === '/api/plex/libraries') return plex || { libraries: clone(PLEX) };
      if (url.startsWith('/api/settings/disk-usage')) return usage;
      if (url === '/api/dashboard/would-go') return typeof wouldGo === 'function' ? wouldGo() : wouldGo;
      if (url === '/api/dashboard/stats') return { mode: 'on', storage: { disks, kinds: {} }, notices: [] };
      return null;
    },
    scripts: ['panel/controls.js', 'panel/save.js', 'panel/disks.js', 'panel/places.js'],
  });
  w.places = w.ctx.MM.panel.places;
  w.load = async () => {
    let got;
    w.places.load().then((g) => { got = g; });
    await w.advance();
    return got;
  };
  w.puts = () => w.sent('PUT', '/api/settings').map((r) => r[2]);
  w.block = async (id) => {
    const b = w.places.block(id);
    w.doc.body.appendChild(b.el);
    await w.advance();
    const q = (s) => b.el.querySelector(s);
    const role = (name) => q('[data-role="' + name + '"]');
    return {
      tog: q('[role="switch"]'),
      input: q('input'),
      save: q('button.gl-btn'),
      slot: !!q('[data-slot]'),
      seen: () => ({
        on: q('[role="switch"]').getAttribute('aria-checked') === 'true',
        path: q('input').value,
        note: role('note').textContent,
        warn: role('warn').textContent,
        deletes: role('warn-delete').textContent,
        disk: role('disk').hidden ? '' : role('disk').textContent,
        bar: !!role('disk').querySelector('.dk-bar'),
      }),
    };
  };
  return w;
}

const scenarios = {
  async load(args) {
    const w = page(args);
    const got = await w.load();
    return { got, selected: ['1', '2'].map((id) => w.places.selected(id)), folder: w.places.folderOf(1), title: [w.places.title('1'), w.places.title('9')] };
  },

  async show({ id = '1', ...args }) {
    const w = page(args);
    await w.load();
    const b = await w.block(id);
    return { ...b.seen(), slot: b.slot, asked: w.sent('GET', 'disk-usage').map((r) => r[1]) };
  },

  // The switch of one library, or a folder typed and saved, with the gate asking where told.
  async change({ id = '2', path, yes = true, ...args }) {
    const w = page(args);
    await w.load();
    const b = await w.block(id);
    w.answerYes = yes;
    if (path === undefined) w.click(b.tog);
    else {
      b.input.value = path;
      w.fire(b.input, 'input');
      const unsaved = w.puts().length;
      w.click(b.save);
      if (unsaved) return { unsaved };
    }
    await w.advance(2000);
    return { puts: w.puts(), asked: w.asked.map((a) => a.title), would: w.sent('POST', 'would-go').map((r) => r[2].values), after: b.seen(), selected: w.places.selected(id), folder: w.places.folderOf(id), said: w.said };
  },

  // Two ticks, and two folders, before the first is sent: neither loses the other.
  async together() {
    const w = page({ stored: { plex_libraries: [], disk_thresholds: {} } });
    await w.load();
    w.places.look('1', true);
    w.places.look('2', true);
    w.places.setFolder('1', '/media/films');
    w.places.setFolder('2', ' /media/tv ');
    const before = [w.places.lookedAfter(), w.places.folderOf('2')];
    await w.advance(2000);
    return { before, puts: w.puts(), after: w.places.lookedAfter(), server: w.server };
  },

  // A second change made while what would go for the first is worked out; the first gets a No.
  async noToTheFirst({ one, folders }) {
    const answers = [{ hang: true, then: one }, NOTHING];
    const w = page({ stored: { plex_libraries: [], disk_thresholds: {} }, wouldGo: () => answers.shift() });
    await w.load();
    const change = (id) => (folders ? w.places.setFolder(id, '/media/' + id) : w.places.look(id, true));
    w.answerYes = false;
    change('1');
    await w.advance(1000);
    change('2');
    await w.advance(1000);
    w.release();
    await w.advance(2000);
    return { asked: w.asked.length, puts: w.puts(), first: folders ? w.places.folderOf('1') : w.places.selected('1') };
  },

  // Another admin leaves library 3 alone; this one saves something else, then ticks library 2.
  async anothers() {
    const w = page({ stored: { plex_libraries: ['3'], disk_thresholds: {}, scan_day: 'mon', keep_free_gb: 20 } });
    w.ctx.MM.save.keys('test', ['keep_free_gb']);
    await w.load();
    w.server.plex_libraries = [];
    w.ctx.MM.save.put({ keep_free_gb: 30 });
    await w.advance(1000);
    const seen = w.places.selected('3');
    w.places.look('2', true);
    await w.advance(1000);
    return { seen, stored: w.server.plex_libraries };
  },

  // Typed and not saved, while the block is drawn again.
  async typing() {
    const w = page();
    await w.load();
    const b = await w.block('1');
    b.input.value = '/media/elsewhere';
    w.fire(b.input, 'input');
    w.emit('mm:disks-read');
    await w.advance();
    return b.seen();
  },

  async again() {
    const w = page();
    await w.load();
    w.emit('mm:saved', { keys: ['plex_url'] });
    await w.advance();
    return { asked: w.sent('GET', '/api/plex/libraries').length };
  },
};

run(scenarios);
