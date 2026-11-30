// Runs watch/core.js and watch/explore.js against the fake DOM, with the search page and the grid
// it stands on as stubs, and prints one scenario's outcome as JSON.
// Usage: node watch_explore_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const { makeDocument, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* *frames*: where the frames asked for wait to be run, or none to run them at once.
   *still*: whether the person asks for reduced motion, as they do unless told. */
function load(data, frames, still = true) {
  const doc = makeDocument();
  const replies = {};
  const lists = [];
  const layers = [];
  const closed = [];
  const tokens = [];
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, Set, Map, URLSearchParams,
    setTimeout: () => 0, clearTimeout: () => {}, requestAnimationFrame: (fn) => (frames ? frames.push(fn) : fn()),
    matchMedia: (q) => ({ matches: still || !/reduced-motion/.test(q) }), getComputedStyle: () => ({ getPropertyValue: () => '' }),
    location: { search: '' },
    addEventListener: () => {},
    MM: { api: { get: (url) => Promise.resolve(replies[url]) } },
    MMWatch: {
      address: { layer(def) { layers.push(def); }, push() {}, replace() {}, back() {}, retitle() {}, url: () => '/', top: () => 'explore', location: () => ctx.location, name() {} },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const run = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  ['core/dom.js', 'watch/core.js'].forEach(run);
  const el = ctx.MMWatch.core.el;
  const opened = [];
  const stage = {
    data, open(node, name, what, atOnce) { opened.push({ node, what, atOnce: !!atOnce }); }, close(until) { closed.push(until); }, grow() {}, rise() {}, say() {}, token(what) { tokens.push(what); }, spring() {},
    face: () => el('span', '', el('span')),
    head: (title) => el('h2', 'results-group__title', title),
  };
  ctx.MMWatch.search = {
    stage, composing: () => false,
    isHeld: (item) => !!item.in_library,
    tmdbCard: (item) => el('a', 'watch-card', item.title),
  };
  ctx.MMWatch.grid = { list: (host, opts) => { lists.push(opts); return { stop() {} }; } };
  run('watch/explore.js');
  return { ctx, replies, lists, opened, layers, closed, tokens };
}

const TITLE = (n, held) => ({ ref: 'tmdb-movie-' + n, title: 'T' + n, kind: 'movie', in_library: held });

const scenarios = {
  // The heading over what a person is known for that the library does not hold, by what is set up.
  async personHeads() {
    const heads = async (can) => {
      const p = load({ can_download: can });
      p.replies['/api/watch/person/9001'] = { tmdb_configured: true, person: { person_id: 9001, name: 'Mara Ellison' },
        items: [TITLE(1, true), TITLE(2, false)], total: 2, in_library: 1, next_page: null };
      p.ctx.MMWatch.explore.openPerson({ person_id: 9001, name: 'Mara Ellison' }, null);
      const page = await p.lists[0].fetchPage(1);
      await settle();
      return page.cards.filter((n) => n.tagName === 'H2').map((n) => n.textContent);
    };
    return {
      both: await heads({ movie: true, show: true }),
      films: await heads({ movie: true, show: false }),
      none: await heads({ movie: false, show: false }),
    };
  },

  // Opened under a photo in flight: the rows under the bar go at once, and what is said of the
  // person and their titles waits for the photo to land, not to cost the flight its frames.
  async heldUntilLanded() {
    const p = load({ can_download: { movie: true, show: true } });
    p.replies['/api/watch/person/9001'] = { tmdb_configured: true, person: { person_id: 9001, name: 'Mara Ellison', job: 'Actor' },
      items: [TITLE(1, true)], total: 1, in_library: 1, next_page: null };
    let land;
    p.ctx.MMWatch.explore.openPerson({ person_id: 9001, name: 'Mara Ellison' }, null, new Promise((ok) => { land = ok; }));
    const facts = () => p.opened[0].node.querySelector('.explore-facts').textContent;
    let cards = null;
    p.lists[0].fetchPage(1).then((page) => { cards = page.cards.length; });
    await settle();
    const flying = { facts: facts(), cards, atOnce: p.opened[0].atOnce };
    land();
    await settle();
    return { flying, landed: { facts: facts(), cards } };
  },
};

Object.assign(scenarios, {
  // Back to a title kept as it was, the rows wait for the person's photo to land; other ways out wait for nothing.
  async closedUnderATitle() {
    const close = async (how, waiting) => {
      const p = load({});
      let land;
      p.ctx.MMWatch.detail = { waiting: () => waiting };
      p.ctx.MMWatch.cast = { landing: () => new Promise((ok) => { land = ok; }) };
      p.layers.filter((l) => l.name === 'explore')[0].close(how);
      const until = p.closed[0];
      if (!until) return null;
      let done = false;
      until.then(() => { done = true; });
      await settle();
      const early = done;
      land();
      await settle();
      return [early, done];
    };
    return { title: await close('pop', true), rows: await close('pop', false), pushed: await close('push', true) };
  },

  // Thirty titles come a frame apart, twelve at a time, not all in the frame the photo lands in; the first part counts them all.
  async batches() {
    const frames = [];
    const p = load({ can_download: { movie: true, show: true } }, frames);
    p.replies['/api/watch/person/9001'] = { tmdb_configured: true, person: { person_id: 9001, name: 'Mara Ellison', job: 'Actor' },
      items: Array.from({ length: 30 }, (_, n) => TITLE(n, n < 5)), total: 30, in_library: 5, next_page: null };
    p.ctx.MMWatch.explore.openPerson({ person_id: 9001, name: 'Mara Ellison' }, null);
    const sizes = [];
    let next = 1;
    while (next !== null) {
      let page = null;
      p.lists[0].fetchPage(next).then((got) => { page = got; });
      await settle();
      const early = page !== null;
      frames.splice(0).forEach((fn) => fn(0));
      await settle();
      sizes.push([page.cards.length, early, page.count]);
      next = page.next;
    }
    return sizes;
  },

  // What stands below the heading is not drawn while the photo flies.
  async keptBack() {
    const p = load({ can_download: { movie: true, show: true } });
    p.replies['/api/watch/person/9001'] = { tmdb_configured: true, person: { person_id: 9001, name: 'Mara Ellison', job: 'Actor' },
      items: [TITLE(1, true)], total: 1, in_library: 1, next_page: null, known_for: [TITLE(2, false)] };
    let land;
    p.ctx.MMWatch.explore.openPerson({ person_id: 9001, name: 'Mara Ellison' }, null, new Promise((ok) => { land = ok; }));
    const node = p.opened[0].node;
    const look = () => ({ known: node.querySelector('.explore-known').hidden, grid: node.querySelector('.explore-grid').hidden });
    await settle();
    const flying = look();
    land();
    await settle();
    return { flying, landed: look() };
  },
});

Object.assign(scenarios, {
  // A person with no biography: the placeholder for it folds shut, so Known for under it rises, not jumps.
  async noStory() {
    const open = async (still) => {
      const p = load({ can_download: { movie: true, show: true } }, null, still);
      const anims = [];
      Object.getPrototypeOf(p.ctx.document.createElement('div')).animate = function (frames, opts) {
        const a = { node: this, frames, opts, cancel() {}, onfinish: null };
        anims.push(a);
        return a;
      };
      p.replies['/api/watch/person/9001'] = { tmdb_configured: true, person: { person_id: 9001, name: 'Mara Ellison', job: 'Actor', biography: '' },
        items: [TITLE(1, true)], total: 1, in_library: 1, next_page: null, known_for: [TITLE(2, false)] };
      p.ctx.MMWatch.explore.openPerson({ person_id: 9001, name: 'Mara Ellison' }, null);
      const story = p.opened[0].node.querySelector('.explore-story');
      await p.lists[0].fetchPage(1);
      await settle();
      const fold = anims.filter((a) => a.node === story)[0];
      const look = () => ({ hidden: !!story.hidden, lines: story.querySelectorAll('.skel').length });
      const out = { now: look(), fold: fold ? { frames: fold.frames, ms: fold.opts.duration } : null };
      if (fold) { fold.onfinish(); out.after = look(); }
      return out;
    };
    return { moving: await open(false), still: await open(true) };
  },
});

Object.assign(scenarios, {
  // The word in the search bar's chip once a category's page has answered, with and without a short name.
  async genreChip() {
    const chip = async (genre, listed) => {
      const p = load({ can_download: { movie: true, show: true } });
      p.ctx.MM.api.get = (url) => Promise.resolve(url === '/api/watch/explore' ? { tmdb_configured: true, genres: [genre], decades: [], library: {}, people: [] } : { tmdb_configured: true, genre, items: [], total: 0, in_library: 0, next_page: null });
      if (listed) await p.ctx.MMWatch.explore.categories();
      p.ctx.MMWatch.explore.openGenre(genre.id, {}, null);
      await p.lists[0].fetchPage(1);
      await settle();
      return { chip: p.opened[0].what.name, later: p.tokens.map((t) => t.name), title: p.opened[0].node.querySelector('.explore-title').textContent };
    };
    return {
      short: await chip({ id: 'science-fiction', name: 'Science Fiction', short: 'Sci-fi', types: ['movie', 'tv'] }, true),
      linked: await chip({ id: 'science-fiction', name: 'Science Fiction', short: 'Sci-fi', types: ['movie', 'tv'] }, false),
      none: await chip({ id: 'drama', name: 'Drama', types: ['movie', 'tv'] }, true),
    };
  },
});

Object.assign(scenarios, {
  // What the tab is named after: the open page's own heading, the full name once it arrives.
  async tabHeading() {
    const heading = (p) => p.layers.filter((l) => l.name === 'explore')[0].heading();
    const genre = { id: 'drama', name: 'Drama', types: ['movie', 'tv'] };
    const g = load({ can_download: { movie: true, show: true } });
    g.ctx.MM.api.get = (url) => Promise.resolve(url === '/api/watch/explore' ? { tmdb_configured: true, genres: [genre], decades: [], library: {}, people: [] } : { tmdb_configured: true, genre, items: [], total: 0, in_library: 0, next_page: null });
    await g.ctx.MMWatch.explore.categories();
    g.ctx.MMWatch.explore.openGenre('drama', {}, null);
    const out = { genre: heading(g) };
    const u = load({ can_download: { movie: true, show: true } });
    u.ctx.MM.api.get = (url) => Promise.resolve({ tmdb_configured: true, genre: { id: 'sci-fi-x', name: 'Science Fiction', types: ['movie', 'tv'] }, items: [], total: 0, in_library: 0, next_page: null });
    const seen = [];
    u.ctx.MMWatch.address.retitle = () => seen.push(heading(u));
    u.ctx.MMWatch.explore.openGenre('sci-fi-x', {}, null);
    out.placeholder = heading(u);
    await u.lists[0].fetchPage(1);
    await settle();
    out.retitled = seen;
    const p = load({ can_download: { movie: true, show: true } });
    p.replies['/api/watch/person/9001'] = { tmdb_configured: true, person: { person_id: 9001, name: 'Mara Ellison', job: 'Actor' },
      items: [TITLE(1, true)], total: 1, in_library: 1, next_page: null };
    p.ctx.MMWatch.explore.openPerson({ person_id: 9001, name: 'Mara' }, null);
    out.person = heading(p);
    const q = load({ can_download: { movie: true, show: true } });
    const el = q.ctx.MMWatch.core.el;
    q.ctx.MMWatch.search.stage.face = () => { const face = el('span'); face.appendChild(el('span')); return face; };
    q.replies['/api/watch/person/9001'] = p.replies['/api/watch/person/9001'];
    q.ctx.MMWatch.explore.openPerson({ person_id: 9001 }, null);
    out.unnamed = heading(q);
    await q.lists[0].fetchPage(1);
    await settle();
    out.named = heading(q);
    return out;
  },
});

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
