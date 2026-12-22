// The title overlay of a title evicted for room: its words, its picture and the way back.
// It borrows the page builder of watch_detail_harness.js.
// Usage: TZ=UTC node watch_detail_evicted_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const { click, settle } = require('./fake_dom');

const source = fs.readFileSync(path.join(__dirname, 'watch_detail_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, primary, base, chipsOf };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, primary, base, chipsOf } = mod.exports;

const AGAIN = { url: '/api/media/redownload', body: { title: 'The Lantern Keepers', tmdb_id: 6001 } };

// The line the server words of when the film was evicted and why.
const FILM_NOTE = 'Evicted yesterday to make room for Quiet Engines.';
const SHOW_NOTE = 'Seasons 1–2 were evicted on 21 November to make room for Brightwater.';

/* As the server says it, the page's clock standing at noon on 24 Nov 2026. */
function evicted(step, pct) {
  return { season: null, at: '2026-11-23T03:10:00+00:00', size: '14.2 GB', for: 'To make room for Quiet Engines', step, pct, request: AGAIN };
}

function film(step, pct) {
  return base({
    ref: 'tmdb-movie-6001', title: 'The Lantern Keepers', evicted: evicted(step, pct), download_again: true,
    evicted_note: step === 'evicted' ? FILM_NOTE : null,
    download: { state: null, pct: null, answered: true, mail: 'on', service: 'radarr', tmdb_id: 6001, request: AGAIN },
  });
}

const BACK = base({ ref: 'tmdb-movie-6001', title: 'The Lantern Keepers', evicted: null,
  download: { state: null, pct: null, answered: true, service: 'radarr', tmdb_id: 6001, request: { url: '/api/search/download' } } });

function look(p) {
  const hero = p.q('.ttl__hero');
  return { kind: p.text('.ttl__kind'), primary: primary(p) && primary(p).text, under: p.text('[data-ttl-part="under"]'),
    drained: hero.classList.contains('is-evicted'), got: hero.style['--ttl-got'] || null };
}

const scenarios = {
  // Opened, pressed, followed until it is back: the reply of each poll is the title's own.
  async filmWayBack() {
    let reply = film('evicted', null);
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const opened = look(p);
    reply = film('queued', null);
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    const queued = Object.assign(look(p), { posted: p.posts.map((x) => x.url), toasts: p.toasts.map((t) => t.message) });
    reply = film('downloading', 40);
    p.tick();
    await settle();
    const downloading = look(p);
    reply = BACK;
    p.tick();
    await settle();
    const ready = Object.assign(look(p), { toasts: p.toasts.map((t) => t.message), events: p.events.map((e) => e.download_state) });
    return { opened, queued, downloading, ready };
  },

  // Download again for someone with no email: nothing promises one, and the way to add one is there.
  // *mail* null: the server sends no mail, so nothing is said of email.
  async filmNoEmail(mail = 'none') {
    let reply = film('evicted', null);
    reply.download.mail = mail;
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    reply = film('queued', null);
    reply.download.mail = mail;
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    const links = p.ttl().querySelectorAll('[data-ttl-part="under"] a').map((a) => a.getAttribute('href'));
    return { toasts: p.toasts.map((t) => t.message), link: links.find((h) => h.startsWith('/?you=')), under: p.text('[data-ttl-part="under"]') };
  },

  async filmNoMailServer() { return scenarios.filmNoEmail(null); },

  // The title answers Downloading with nothing downloaded while the way back is Queued: the page says Queued.
  async queuedIsNotOnePercent() {
    const reply = film('queued', null);
    reply.download.state = 'downloading';
    reply.download.pct = 0;
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const opened = primary(p).text;
    p.tick();
    await settle();
    return { opened, polled: primary(p).text };
  },

  // A library film evicted since it was listed: its library address answers with its TMDB title.
  async evictedSince() {
    const p = load({ routes: { '/api/watch/title/movie-120': { ok: true, library_ref: 'tmdb-movie-6001' },
      '/api/watch/title/tmdb-movie-6001': film('evicted', null) } });
    p.run();
    p.ctx.MMWatch.detail.open('movie-120', { title: 'The Lantern Keepers' });
    await settle();
    return Object.assign(look(p), { events: p.events.map((e) => e.download_state), hash: p.loc.hash, admin: p.ttl().classList.contains('ttl--admin') });
  },

  // An admin sees what the eviction was, and from Ready that it is on disk again.
  async adminFacts() {
    let reply = film('evicted', null);
    const facts = { size: '14.2 GB', size_bytes: 1, added: null, last_watched: '2026-11-03T20:00:00+00:00', last_watched_by_you: true, last_watched_place: 2460, deletion: null, deletions: [],
      keep: null, cleanup: null, evicted: { at: '2026-11-23T03:10:00+00:00' },
      actions: { keep_wrapper: null, delete: null } };
    const p = load({ admin: true, adminApi: {}, clock: true, routes: {
      '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
      '/api/watch/admin/title/tmdb-movie-6001': facts } });
    const rows = () => p.ttl().querySelectorAll('.ttl-facts__list > *').map((n) => n.textContent);
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const gone = rows();
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    reply = film('ready', null);
    reply.download.state = 'in_library';
    p.tick();
    await settle();
    return { facts: gone, ready: rows(), gets: p.gets.filter((g) => g.indexOf('/admin/') >= 0) };
  },

  // On disk again, no scan has seen it: the rows its facts' placeholder holds while they are asked for, as the title
  // says whether the date it came is kept.
  async backOnDiskPlaceholder() {
    const out = {};
    for (const added of [false, true]) {
      const reply = film('ready', null);
      reply.download.state = 'in_library';
      reply.facts_ahead = { kept: false, watched_by_you: false, added };
      const p = load({ admin: true, adminApi: {}, clock: true, routes: {
        '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
        '/api/watch/admin/title/tmdb-movie-6001': () => new Promise(() => {}) } });
      p.run();
      p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
      await settle();
      out[added] = p.ttl().querySelectorAll('.ttl-facts[aria-busy="true"] dt').map((n) => n.textContent);
    }
    return out;
  },

  // A show of which every season was evicted, brought back with one press and followed until it is.
  async showWayBack() {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 17503, title: 'Cobblestone Kings' } };
    const gone = (step, pct) => ({ season: 2, at: '2026-11-21T03:10:00+00:00', size: '29.3 GB', for: 'To make room for Brightwater', step, pct });
    const show = (again, step, pct, status, dl) => base({ ref: 'tmdb-tv-17503', kind: 'show', title: 'Cobblestone Kings', download_again: again,
      evicted_note: step === 'evicted' ? 'Season 2 was evicted on 21 November to make room for Brightwater.' : null,
      show_tracked: true, seasons_request: ask, seasons_pending: false, more_seasons: [], evicted_seasons: step === 'ready' ? [] : [gone(step, pct)],
      seasons: [{ number: 2, name: 'Season 2', episode_count: 8, in_library: status === 'held', selected: false, key: null, watched: false,
        status, asked: status !== 'not_asked', askable: status === 'not_asked', refusal: null }],
      download: Object.assign({ answered: true, mail: 'on', service: 'sonarr', tmdb_id: 17503, request: ask }, dl) });
    let reply = show(true, 'evicted', null, 'not_asked', { state: null, pct: null });
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-tv-17503': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-tv-17503', { title: 'Cobblestone Kings' });
    await settle();
    const opened = look(p);
    reply = show(false, 'queued', null, 'queued', { state: 'queued', pct: 0 });
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    const queued = look(p);
    reply = show(false, 'downloading', 55, 'downloading', { state: 'downloading', pct: 55 });
    p.tick();
    await settle();
    const downloading = look(p);
    reply = show(false, 'ready', null, 'held', { state: 'in_library', pct: null });
    p.tick();
    await settle();
    const ready = Object.assign(look(p), { toasts: p.toasts.map((t) => t.message) });
    return { opened, queued, downloading, ready };
  },

  // A library film's facts say what eviction does with it.
  async libraryCleanup() {
    const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120',
      play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
    const facts = { size: '14.2 GB', size_bytes: 1, added: '2023-12-04T10:00:00+00:00', last_watched: null, deletion: null, deletions: [],
      keep: { state: 'none', label: 'Not kept' }, cleanup: { label: 'Reclaimable', sub: 'only if its disk needs room' }, evicted: null,
      actions: { keep_wrapper: null, delete: null } };
    const p = load({ admin: true, adminApi: {}, clock: true, routes: { '/api/watch/title/movie-120': home, '/api/watch/admin/title/movie-120': facts } });
    p.run();
    p.ctx.MMWatch.detail.open('movie-120', { title: 'The Lantern Keepers' });
    await settle();
    return { facts: p.ttl().querySelectorAll('.ttl-facts__list > *').map((n) => n.textContent) };
  },

  // Somebody part-way through it when it was evicted: once it is back, their place is kept.
  async placeKept() {
    const away = film('evicted', null);
    away.evicted.kept_place = 2460;
    const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120',
      play: { label: 'Resume', href: '/watch/play/120', progress_pct: 37, minutes_left: 70 } });
    let reply = away;
    const p = load({ clock: true, playOn: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
      '/api/watch/title/movie-120': home } });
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
    return { primary: primary(p) && primary(p).text, under: p.text('[data-ttl-part="under"]'), playOn: !!p.q('.ttl__play-on') };
  },

  // Back in the library: Ready stands as long as it does on a card, then Play takes its place.
  async readyThenPlay() {
    const away = film('evicted', null);
    away.evicted.kept_place = 2460;
    const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120',
      play: { label: 'Resume', href: '/watch/play/120', progress_pct: 37, minutes_left: 70 } });
    let reply = away;
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
      '/api/watch/title/movie-120': home } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    reply = Object.assign({}, home, { ref: 'tmdb-movie-6001' });
    p.tick();
    await settle();
    const ready = primary(p).text;
    p.clock.now += 1300;
    p.tick();
    await settle();
    return { ready, play: primary(p).text, under: p.text('[data-ttl-part="under"]') };
  },

  // The line under the button eases in once, and is not drawn again over its own fade when the reply lands.
  async noteKeepsEasing() {
    let reply = film('evicted', null);
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.doc.createElement('p').constructor.prototype.getAnimations = function () {
      return this.classList.contains('fade-in') ? [{ animationName: 'fade-in', playState: 'running' }] : [];
    };
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    reply = film('queued', null);
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    const pressed = p.q('[data-ttl-part="under"] .ttl__note');
    await settle();
    const kept = p.q('[data-ttl-part="under"] .ttl__note');
    return { eased: !!pressed && pressed.classList.contains('fade-in'), kept: kept === pressed, said: p.text('[data-ttl-part="under"]') };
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

  // The page drawn again as it lands: a part that moves a little glides to its place; one that moves over
  // half the screen fades out where it was and in where it lands.
  async longMovesLeaveAndArrive() {
    const result = {};
    for (const [name, to] of [['short', 300], ['long', 1500]]) {
      const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120',
        play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
      let reply = film('evicted', null);
      const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
        '/api/watch/title/movie-120': home } });
      const proto = p.doc.createElement('p').constructor.prototype;
      const frames = [];
      // The cast stands lower once the page is drawn again.
      let lead = null;
      const landed = () => !!lead && p.q('.ttl__lead') !== lead;
      proto.getBoundingClientRect = function () {
        const top = this.classList.contains('ttl__castsec') ? (landed() ? to : 100) : 0;
        return { top, bottom: top + 20, left: 0, right: 20, width: 20, height: 20 };
      };
      proto.animate = function (keyframes) {
        if (this.classList.contains('ttl__castsec')) frames.push(keyframes.map((k) => [k.transform, k.opacity === undefined ? null : k.opacity]));
        return { cancel() {}, pending: true, playState: 'running', effect: { getComputedTiming: () => ({ progress: 0 }) } };
      };
      p.run();
      p.ttl().clientHeight = 800;
      p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
      await settle();
      click(p.doc, p.q('[data-ttl-act="primary"]'));
      await settle();
      lead = p.q('.ttl__lead');
      reply = Object.assign({}, home, { ref: 'tmdb-movie-6001' });
      p.tick();
      await settle();
      const kept = frames[0] || [];
      result[name] = { from: kept[0] || null, faded: kept.some((k) => k[1] === 0), to: kept[kept.length - 1] || null };
    }
    return result;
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
      const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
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

  // Drawn again as it lands: a part that is new where another glides through stays unseen till that has passed;
  // one that nothing passes comes at once.
  async newPartWaitsForWhatGlidesThrough() {
    const out = {};
    for (const [name, at] of [['crossed', 200], ['clear', 600]]) {
      const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120',
        play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
      let reply = Object.assign(film('evicted', null), { overview: null });
      const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))),
        '/api/watch/title/movie-120': home } });
      const proto = p.doc.createElement('p').constructor.prototype;
      let lead = null;
      const landed = () => !!lead && p.q('.ttl__lead') !== lead;
      // The cast glides from 100 down to 300, drawn at its glide's start; the overview, new, stands at *at*.
      proto.getBoundingClientRect = function () {
        const top = this.classList.contains('ttl__castsec') ? (landed() ? 300 : 100) + (this.shift || 0)
          : this.classList.contains('ttl__overview') ? at : 0;
        return { top, bottom: top + 20, left: 0, right: 20, width: 20, height: 20 };
      };
      proto.animate = function (keyframes) {
        const m = /translate\([-0-9.]+px, ([-0-9.]+)px\)/.exec(keyframes[0].transform || '');
        this.shift = m ? Number(m[1]) : 0;
        return { cancel() {}, pending: true, playState: 'running', currentTime: 0,
          effect: { getComputedTiming: () => ({ progress: 0 }), getTiming: () => ({ duration: 200, delay: 0 }) } };
      };
      p.run();
      p.ttl().clientHeight = 800;
      p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
      await settle();
      click(p.doc, p.q('[data-ttl-act="primary"]'));
      await settle();
      lead = p.q('.ttl__lead');
      reply = Object.assign({}, home, { ref: 'tmdb-movie-6001' });
      p.tick();
      await settle();
      const words = p.q('.ttl__overview');
      out[name] = { easing: words.classList.contains('fade-in'), waits: words.style.animationDelay || '' };
    }
    return out;
  },

  // A show in the library with Seasons 2 and 3 evicted: ticked, and brought back from the picker.
  async seasonsBack(mail = 'on') {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'The Long Coast' } };
    const season = (number, over) => Object.assign({ number, name: 'Season ' + number, episode_count: 8, in_library: false, selected: false, key: null,
      watched: false, status: 'not_asked', asked: false, askable: true, refusal: null }, over);
    const gone = (n, step) => ({ season: n, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step, pct: null });
    const show = base({ ref: 'show-300', kind: 'show', in_library: true, library_ref: 'show-300', title: 'The Long Coast',
      play: { label: 'Play', href: '/watch/play/41', progress_pct: null, minutes_left: null }, seasons_request: ask, seasons_pending: false,
      seasons: [season(1, { in_library: true, selected: true, key: '301', status: 'held', askable: false })],
      more_seasons: [season(2), season(3)], evicted_seasons: [gone(2, 'evicted'), gone(3, 'evicted')], episodes: [], download: { mail },
      evicted_note: 'Seasons 2–3 were evicted on 21 November to make room for Brightwater.' });
    const queued = Object.assign({}, show, { more_seasons: [season(2, { status: 'queued', asked: true, askable: false }), season(3)],
      evicted_seasons: [gone(2, 'queued'), gone(3, 'evicted')], evicted_note: 'Season 3 was evicted on 21 November to make room for Brightwater.' });
    const p = load({ routes: { '/api/watch/title/show-300': () => Promise.resolve(JSON.parse(JSON.stringify(p.posts.length ? queued : show))) } });
    p.run();
    p.ctx.MMWatch.detail.open('show-300', { title: 'The Long Coast' });
    await settle();
    const go = () => p.q('.season-pick__go');
    const opened = { kind: p.text('.ttl__kind'), chips: chipsOf(p), go: go().hidden, under: p.text('[data-ttl-part="under"]') };
    click(p.doc, p.q('.season-chip[data-season="2"]'));
    const picked = { go: go().textContent, white: go().classList.contains('watch-btn--play') };
    click(p.doc, go());
    const pressed = { go: go().textContent, queued: go().classList.contains('is-queued') };
    await settle();
    return { opened, picked, pressed, after: { go: go().textContent, chip: chipsOf(p)[1], posted: p.posts.map((x) => x.body.search_seasons), note: p.text('.ttl__evicted'),
      toasts: p.toasts.map((t) => t.message), actions: p.toasts.map((t) => t.o && t.o.action && t.o.action.label) } };
  },

  async seasonsBackNoEmail() { return scenarios.seasonsBack('none'); },

  // Seasons on their way back that the library show says together: all held for room, one of
  // them still queued, and one still downloading.
  async seasonsWaitForSpace() {
    const out = {};
    for (const [name, other] of [['waiting', 'waiting_for_space'], ['queued', 'queued'], ['downloading', 'downloading']]) {
      const season = (number, status) => ({ number, name: 'Season ' + number, episode_count: 8, in_library: status === 'held', selected: false,
        key: status === 'held' ? '30' + number : null, watched: false, status, asked: true, askable: false, refusal: null });
      const gone = (n, step) => ({ season: n, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step,
        pct: step === 'downloading' ? 40 : null });
      const show = base({ ref: 'show-300', kind: 'show', in_library: true, library_ref: 'show-300', title: 'The Long Coast',
        play: { label: 'Play', href: '/watch/play/41', progress_pct: null, minutes_left: null }, seasons_pending: false, episodes: [],
        seasons_request: { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'The Long Coast' } },
        seasons: [season(1, 'held')], more_seasons: [season(2, 'waiting_for_space'), season(3, other)], download: { mail: 'on' },
        evicted_seasons: [gone(2, 'queued'), gone(3, other === 'downloading' ? 'downloading' : 'queued')] });
      const p = load({ routes: { '/api/watch/title/show-300': () => Promise.resolve(JSON.parse(JSON.stringify(show))) } });
      p.run();
      p.ctx.MMWatch.detail.open('show-300', { title: 'The Long Coast' });
      await settle();
      const go = p.q('.season-pick__go');
      out[name] = go.hidden ? null : go.textContent;
    }
    return out;
  },

  // A show not in the library with Season 1 evicted and Season 2 never had: its Download is drawn,
  // and the line under it says when and why.
  async partlyEvicted() {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'The Long Coast' } };
    const season = (n) => ({ number: n, name: 'Season ' + n, episode_count: 8, in_library: false, selected: false, key: null, watched: false,
      status: 'not_asked', asked: false, askable: true, refusal: null });
    const gone = { season: 1, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step: 'evicted', pct: null };
    const show = base({ ref: 'tmdb-tv-90', kind: 'show', title: 'The Long Coast', download_again: false, show_tracked: false, seasons_request: ask,
      seasons_pending: false, seasons: [season(1), season(2)], more_seasons: [], evicted_seasons: [gone],
      evicted_note: 'Season 1 was evicted on 21 November to make room for Brightwater.',
      download: { state: null, pct: null, answered: true, service: 'sonarr', tmdb_id: 90, request: ask } });
    const p = load({ routes: { '/api/watch/title/tmdb-tv-90': () => Promise.resolve(JSON.parse(JSON.stringify(show))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-tv-90', { title: 'The Long Coast' });
    await settle();
    return { primary: primary(p) && primary(p).text, note: p.text('.ttl__evicted') };
  },

  // A show whose TMDB lookup failed: the reply names the evicted season only in evicted_seasons.
  async seasonOnlyEvicted() {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'The Long Coast' } };
    const season = (number) => ({ number, name: 'Season ' + number, episode_count: 8, in_library: true, selected: number === 1, key: '30' + number,
      watched: false, status: 'held', asked: true, askable: false, refusal: null });
    const gone = { season: 2, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step: 'evicted', pct: null };
    const show = base({ ref: 'show-300', kind: 'show', in_library: true, library_ref: 'show-300', title: 'The Long Coast',
      play: { label: 'Play', href: '/watch/play/41', progress_pct: null, minutes_left: null }, seasons_request: ask, seasons_pending: false,
      seasons: [season(1), season(3)], more_seasons: [], evicted_seasons: [gone], episodes: [] });
    const p = load({ routes: { '/api/watch/title/show-300': () => Promise.resolve(JSON.parse(JSON.stringify(show))) } });
    p.run();
    p.ctx.MMWatch.detail.open('show-300', { title: 'The Long Coast' });
    await settle();
    click(p.doc, p.q('.season-chip[data-season="2"]'));
    return { chips: chipsOf(p), go: p.q('.season-pick__go').textContent };
  },

  // Every season evicted: both ticked, and the line under them does not say that none are picked.
  async allEvictedSummary() {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 17509, title: 'Northern Line' } };
    const gone = (n) => ({ season: n, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step: 'evicted', pct: null });
    const season = (n) => ({ number: n, name: 'Season ' + n, episode_count: 8, in_library: false, selected: false, key: null, watched: false,
      status: 'not_asked', asked: false, askable: true, refusal: null });
    const show = base({ ref: 'tmdb-tv-17509', kind: 'show', title: 'Northern Line', download_again: true, show_tracked: true, seasons_request: ask,
      seasons_pending: false, seasons: [season(1), season(2)], more_seasons: [], evicted_seasons: [gone(1), gone(2)], evicted_note: SHOW_NOTE,
      download: { state: null, pct: null, answered: true, service: 'sonarr', tmdb_id: 17509, request: ask } });
    const p = load({ routes: { '/api/watch/title/tmdb-tv-17509': () => Promise.resolve(JSON.parse(JSON.stringify(show))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-tv-17509', { title: 'Northern Line' });
    await settle();
    return { chips: chipsOf(p), summary: p.text('.season-pick__summary') };
  },

  // Every season evicted: the picks, the line above and under the chips and Select all follow one another.
  async evictedPicks() {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 17509, title: 'Northern Line' } };
    const gone = (n, step) => ({ season: n, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step, pct: null });
    const season = (n) => ({ number: n, name: 'Season ' + n, episode_count: 8, in_library: false, selected: false, key: null, watched: false,
      status: 'not_asked', asked: false, askable: true, refusal: null });
    const show = (second) => base({ ref: 'tmdb-tv-17509', kind: 'show', title: 'Northern Line', download_again: second === 'evicted', show_tracked: true,
      seasons_request: ask, seasons_pending: false, seasons: [season(1), season(2)], more_seasons: [],
      evicted_seasons: [gone(1, 'evicted'), gone(2, second)],
      evicted_note: second === 'evicted' ? SHOW_NOTE : 'Season 1 was evicted on 21 November to make room for Brightwater.',
      download: { state: null, pct: null, answered: true, service: 'sonarr', tmdb_id: 17509, request: ask } });
    const p = load({ routes: { '/api/watch/title/tmdb-tv-17509': () => Promise.resolve(JSON.parse(JSON.stringify(show(p.posts.length ? 'queued' : 'evicted')))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-tv-17509', { title: 'Northern Line' });
    await settle();
    const look = () => ({ all: p.q('[data-ttl-act="pick-all"]').getAttribute('aria-disabled'), none: p.q('[data-ttl-act="pick-none"]').getAttribute('aria-disabled'),
      foot: p.q('.season-pick__foot').hidden, summary: p.text('.season-pick__summary'), note: p.text('.ttl__evicted'), primary: primary(p).text });
    const every = look();
    click(p.doc, p.q('.season-chip[data-season="1"]'));
    const one = look();
    click(p.doc, p.q('.season-chip[data-season="2"]'));
    const nothing = look();
    click(p.doc, p.q('[data-ttl-act="pick-all"]'));
    const again = look();
    click(p.doc, p.q('.season-chip[data-season="1"]'));
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return { every, one, nothing, again, pressed: look(), chips: chipsOf(p) };
  },

  // From a show of which seasons came back: the grey Pick seasons stays, as Play stays on a card.
  async seasonsBackReady() {
    const ask = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'The Long Coast' } };
    const season = (number, over) => Object.assign({ number, name: 'Season ' + number, episode_count: 8, in_library: false, selected: false, key: null,
      watched: false, status: 'not_asked', asked: false, askable: true, refusal: null }, over);
    const gone = (n, step) => ({ season: n, at: '2026-11-21T03:10:00+00:00', size: '9.0 GB', for: 'To make room for Brightwater', step, pct: null });
    const held = (n) => season(n, { in_library: true, selected: true, key: '30' + n, status: 'held', askable: false });
    const show = (state) => base({ ref: 'show-300', kind: 'show', in_library: true, library_ref: 'show-300', title: 'The Long Coast',
      play: { label: 'Play', href: '/watch/play/41', progress_pct: null, minutes_left: null }, seasons_request: ask, seasons_pending: false,
      seasons: state === 'back' ? [held(1), held(2)] : [held(1)], more_seasons: state === 'back' ? [] : [season(2, state === 'queued' ? { status: 'queued', asked: true, askable: false } : {})],
      evicted_seasons: state === 'back' ? [] : [gone(2, state)], episodes: [] });
    let state = 'evicted';
    const p = load({ clock: true, routes: { '/api/watch/title/show-300': () => Promise.resolve(JSON.parse(JSON.stringify(show(state)))) } });
    p.run();
    p.ctx.MMWatch.detail.open('show-300', { title: 'The Long Coast' });
    await settle();
    const go = () => { const g = p.q('.season-pick__go'); return g && { hidden: g.hidden, text: g.textContent, disabled: g.getAttribute('aria-disabled'), grey: g.classList.contains('watch-btn--grey') }; };
    click(p.doc, p.q('.season-chip[data-season="2"]'));
    state = 'queued';
    click(p.doc, p.q('.season-pick__go'));
    await settle();
    const queued = go();
    state = 'back';
    p.tick();
    await settle();
    return { queued, back: go(), chips: chipsOf(p) };
  },

  // Download again: the button's place never holds nothing, at the press nor when the reply lands.
  async pressedSpot() {
    let reply = film('evicted', null);
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const spot = () => { const n = p.q('[data-ttl-act="primary"]'); return n && { text: n.textContent.trim(), faded: n.classList.contains('fade-in') }; };
    reply = film('queued', null);
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    const pressed = spot();
    await settle();
    const queued = spot();
    reply = film('downloading', 40);
    p.tick();
    await settle();
    return { pressed, queued, downloading: spot() };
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

  // The details come with a poll's reply before the retry looks again: they are drawn then, whatever the page is doing.
  async detailsFromAPoll() {
    const bare = Object.assign(film('evicted', null), { tagline: null, cast: [], genres: [] });
    const full = Object.assign(film('queued', null), { tagline: 'Some things come back.' });
    let reply = bare;
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(reply))) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const first = p.text('[data-ttl-part="tagline"]');
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    reply = full;
    // The retry waits; the poll comes first.
    const polls = p.timers.splice(0).filter((t) => t.ms === 5000);
    polls.forEach((t) => t.fn());
    await settle();
    return { first, then: p.text('[data-ttl-part="tagline"]'), primary: primary(p).text };
  },

  // The facts asked for twice in a row: the last answer is the one drawn, whichever lands last.
  async factsOutOfOrder() {
    const bare = Object.assign(film('evicted', null), { tagline: null, cast: [], genres: [] });
    const asked = [];
    const facts = (size) => ({ size, size_bytes: 1, added: null, last_watched: null, last_watched_by_you: false, deletion: null, deletions: [],
      keep: null, cleanup: null, evicted: null, actions: { keep_wrapper: null, delete: null } });
    const p = load({ admin: true, adminApi: {}, clock: true, routes: {
      '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(bare))),
      '/api/watch/admin/title/tmdb-movie-6001': () => new Promise((resolve) => asked.push(resolve)) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    asked.splice(0).forEach((resolve) => resolve(facts('14.2 GB')));
    await settle();
    // Two readings of the title in a row, each asking for the facts.
    p.tick();
    p.tick();
    await settle();
    const count = asked.length;
    asked[count - 1](facts('48.0 GB'));
    await settle();
    asked[0](facts('39.0 GB'));
    await settle();
    return { asked: count, size: p.q('.ttl-facts__list dd').textContent };
  },

  // The facts read again: a value that changed reads its new words at once, and a row that was not there comes in whole.
  async factsEaseWhatChanged() {
    const bare = Object.assign(film('evicted', null), { tagline: null, cast: [], genres: [] });
    let kept = null;
    let cleanup = null;
    const facts = () => ({ size: kept ? '48.0 GB' : '14.2 GB', size_bytes: 1, added: null, last_watched: null, last_watched_by_you: false, deletion: null, deletions: [],
      keep: kept, cleanup, evicted: null, actions: { keep_wrapper: null, delete: null } });
    const p = load({ admin: true, adminApi: {}, clock: true, routes: {
      '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(bare))),
      '/api/watch/admin/title/tmdb-movie-6001': () => Promise.resolve(facts()) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    kept = { state: 'kept', label: 'Kept' };
    cleanup = { label: 'Reclaimable', sub: '' };
    p.tick();
    await settle();
    const rows = {};
    p.ttl().querySelectorAll('.ttl-facts__list dd').forEach((dd) => {
      rows[dd.previousElementSibling.textContent] = [dd.textContent, dd.previousElementSibling.classList.contains('is-swapping-in'), dd.classList.contains('is-swapping-in')];
    });
    return rows;
  },

  // The page drawn again where it stands: the facts shown stay the very box they were, till they are read anew.
  async factsStayWhileTheTitleIsDrawnAgain() {
    const bare = Object.assign(film('evicted', null), { tagline: null, cast: [], genres: [] });
    let answer = (v) => Promise.resolve(v);
    const facts = { size: '14.2 GB', size_bytes: 1, added: null, last_watched: null, last_watched_by_you: false, deletion: null, deletions: [],
      keep: null, cleanup: null, evicted: null, actions: { keep_wrapper: null, delete: null } };
    const p = load({ admin: true, adminApi: {}, clock: true, routes: {
      '/api/watch/title/tmdb-movie-6001': () => Promise.resolve(JSON.parse(JSON.stringify(bare))),
      '/api/watch/admin/title/tmdb-movie-6001': () => answer(facts) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-6001', { title: 'The Lantern Keepers' });
    await settle();
    const box = p.q('.ttl-facts');
    answer = () => new Promise(() => {});
    p.tick();
    await settle();
    return { same: p.q('.ttl-facts') === box, rows: p.q('.ttl-facts__list dd').textContent };
  },

  // A film back in the library before the scan restores progress: its kept place, on a fresh open.
  async keptOnOpen() {
    const home = base({ ref: 'movie-120', title: 'The Lantern Keepers', in_library: true, library_ref: 'movie-120', kept_place: 2460,
      play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
    const p = load({ routes: { '/api/watch/title/movie-120': home } });
    p.run();
    p.ctx.MMWatch.detail.open('movie-120', { title: 'The Lantern Keepers' });
    await settle();
    return { under: p.text('[data-ttl-part="under"]') };
  },
};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}).catch((err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
