// The title overlay of a title evicted for room: its words, its picture and the way back.
// It borrows the page builder of watch_detail_harness.js.
// Usage: TZ=UTC node watch_detail_evicted_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const { click, settle } = require('./fake_dom');

const source = fs.readFileSync(path.join(__dirname, 'watch_detail_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, primary, base, nowOf, onItsWay };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, primary, base, nowOf, onItsWay } = mod.exports;

const AGAIN = { url: '/api/media/redownload', body: { title: 'The Lantern Keepers', tmdb_id: 6001 } };

// The line the server words of when the film was evicted and why.
const FILM_NOTE = 'Evicted yesterday to make room for Quiet Engines.';
/* As the server says it, the page's clock standing at noon on 24 Nov 2026. */
function evicted(step, pct) {
  return { season: null, at: '2026-11-23T03:10:00+00:00', size: '14.2 GB', for: 'To make room for Quiet Engines', step, pct, request: AGAIN };
}

function film(step, pct) {
  return base({
    ref: 'tmdb-movie-6001', title: 'The Lantern Keepers', evicted: evicted(step, pct), download_again: true,
    evicted_note: step === 'evicted' ? FILM_NOTE : null,
    download: { state: null, pct: null, answered: true, mail: 'on', service: 'radarr', tmdb_id: 6001, request: AGAIN },
    now: nowOf({ mail: 'on', evicted: { said: FILM_NOTE, kept_place: null, request: AGAIN } }),
  });
}

function look(p) {
  return { kind: p.text('.ttl__kind'), primary: primary(p) && primary(p).text, under: p.text('[data-ttl-part="under"]') };
}

const scenarios = {
  // A library film evicted since it was listed: its library address answers with its TMDB title.
  async evictedSince() {
    const p = load({ routes: { '/api/watch/title/movie-120': { ok: true, library_ref: 'tmdb-movie-6001' },
      '/api/watch/title/tmdb-movie-6001': film('evicted', null) } });
    p.run();
    p.ctx.MMWatch.detail.open('movie-120', { title: 'The Lantern Keepers' });
    await settle();
    return Object.assign(look(p), { events: p.events.map((e) => e.download_state), hash: p.loc.hash, admin: p.ttl().classList.contains('ttl--admin') });
  },

  // A held film whose file is lost: refused while its disk is away, then there again.
  async lost() {
    const request = { url: '/api/watch/title/tmdb-movie-6001/again', body: {} };
    const lost = film('evicted', null);
    lost.now = nowOf({ mail: 'on', plex: { note: 'Its file is lost.', badge: 'Can’t play yet', request } });
    let answer = () => Promise.reject({ status: 409, message: 'The disk is away.', data: { message: 'The disk is away.', unchanged: true } });
    const p = load({ routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(lost))) },
      posted: { [request.url]: () => answer() } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const offered = look(p);
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    const refused = p.text('[data-ttl-part="under"]');
    answer = () => Promise.resolve({ ok: true, back: true, message: 'It is there again.' });
    click(p.doc, p.q('[data-ttl-act="retry"]'));
    await settle();
    answer = () => Promise.reject({ status: 403, data: { message: 'Only an admin can.', unchanged: true, retry: false } });
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return { offered, refused, final: p.text('[data-ttl-part="under"]'), posts: p.posts.map((x) => x.url), toasts: p.toasts.map((t) => t.message) };
  },

  // Back in the library under a ref the server cannot rate: the thumbs on show stay, and rate the title by its TMDB ref.
  async thumbsStayAcrossTheRef() {
    const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120',
      play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
    let reply = film('evicted', null);
    const p = load({ clock: true, thumbs: true, routes: {
      '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
      '/api/watch/title/movie-120': home,
      '/api/watch/ratings?refs=tmdb-movie-6001': () => Promise.resolve({ ok: true, ratings: { 'tmdb-movie-6001': { level: null, rateable: true } } }),
      '/api/watch/ratings?refs=movie-120': () => Promise.resolve({ ok: true, ratings: { 'movie-120': { level: null, rateable: false } } }) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    reply = Object.assign({}, home, { ref: 'tmdb-movie-6001' });
    p.tick();
    await settle();
    p.tick();
    await settle();
    const rate = p.q('.rate');
    const shown = !!rate && !rate.hidden;
    if (shown) click(p.doc, p.q('[data-ttl-act="rate-1"]'));
    return { shown, rated: p.posts.filter((x) => /\/ratings\//.test(x.url)).map((x) => x.url) };
  },

  // Drawn again as it lands: the same people keep the very items on show, pictures and all; other people take
  // their place only once their pictures have come.
  async castKeptAtReady() {
    const out = {};
    const person = (id, name) => ({ person_id: id, name, character: 'Self', profile_url: '/api/watch/person/' + id + '.jpg' });
    for (const [name, later] of [['same', [person(1, 'Ada Moss')]], ['other', [person(2, 'Ben Tarn')]]]) {
      const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120', cast: later,
        play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
      let reply = Object.assign(film('evicted', null), { cast: [person(1, 'Ada Moss')] });
      const asked = reply;
      const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
        // Queued from the press on, until it is in the library.
        '/api/watch/title/tmdb-movie-6001/now': () => Promise.resolve(JSON.parse(JSON.stringify(reply === asked ? nowOf({ item: onItsWay('queued') }) : reply.now))),
        '/api/watch/title/movie-120': home } });
      p.run();
      p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
      await settle();
      const shown = p.q('.ttl-cast__item img');
      click(p.doc, p.q('[data-ttl-act="primary"]'));
      await settle();
      reply = Object.assign({}, home, { ref: 'tmdb-movie-6001' });
      p.tick();
      await settle();
      const atReady = { kept: p.q('.ttl-cast__item img') === shown, names: p.text('.ttl-cast') };
      p.tick();
      await settle();
      out[name] = { atReady, after: p.text('.ttl-cast') };
    }
    return out;
  },

  // TMDB failed at first: the film comes without a tagline, cast or genres, and is read again.
  async detailsRetried() {
    const bare = Object.assign(film('evicted', null), { tagline: null, cast: [], genres: [] });
    const full = Object.assign(film('evicted', null), { tagline: 'Some things come back.' });
    let reply = bare;
    const p = load({ routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const first = p.text('[data-ttl-part="tagline"]');
    reply = full;
    p.tick();
    await settle();
    return { first, then: p.text('[data-ttl-part="tagline"]') };
  },

};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}).catch((err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
