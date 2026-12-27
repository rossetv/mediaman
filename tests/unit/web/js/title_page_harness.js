// How the title overlay (watch/detail.js) puts js/title/ on its page: what a press sends, when the
// title is read again, and an admin's card. It borrows the page builder of watch_detail_harness.js.
// Usage: node title_page_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const { click, settle } = require('./fake_dom');

const source = fs.readFileSync(path.join(__dirname, 'watch_detail_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, primary, base, nowOf, onItsWay };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, primary, base, nowOf, onItsWay } = mod.exports;

const copy = (x) => JSON.parse(JSON.stringify(x));
const season = (number, more) => Object.assign({ number, status: 'not_asked', asked: false, askable: true, refusal: null,
  have: 0, out: 8, all: 8, stopped: 0, airs: null, evicted: null, part: null, coming: [] }, more);
const REQUEST = (type, id) => ({ url: '/api/search/download', body: { media_type: type, tmdb_id: id, title: 'Meridian' } });

function film(more) {
  return base(Object.assign({ ref: 'tmdb-movie-77', tmdb_ref: 'tmdb-movie-77',
    download: { answered: true, request: REQUEST('movie', 77) } }, more));
}

/* A show of *count* seasons, those of *held* here; *tracked* once the downloader follows it. */
function show(count, held, tracked) {
  const seasons = [];
  for (let n = 1; n <= count; n++) {
    seasons.push(held.includes(n) ? season(n, { status: 'held', askable: false, have: 8 }) : season(n));
  }
  return base({ ref: 'tmdb-tv-90', tmdb_ref: 'tmdb-tv-90', kind: 'show', title: 'Meridian',
    seasons: seasons.map((s) => ({ number: s.number, name: 'Season ' + s.number, episode_count: 8, in_library: held.includes(s.number), selected: false })),
    download: { answered: true, request: REQUEST('tv', 90) }, seasons_request: REQUEST('tv', 90),
    now: nowOf({ tracked, seasons }) });
}

/* The title *data* open, *now* being what its `now` answers from then on. */
async function opened(data, opts = {}) {
  const state = { data, now: data.now };
  const ref = data.ref;
  const p = load(Object.assign({ routes: Object.assign({
    ['/api/watch/title/' + ref]: () => Promise.resolve(copy(state.data)),
    ['/api/watch/title/' + ref + '/now']: () => Promise.resolve(copy(state.now)),
  }, opts.routes) }, { admin: opts.admin, posted: opts.posted, manage: opts.manage }));
  p.run();
  p.ctx.MMWatch.detail.open(ref, { push: true });
  await settle();
  p.state = state;
  return p;
}

const press = async (p, node) => { click(p.doc, node); await settle(); };
const main = (p) => p.q('[data-ttl-act="primary"]');
const under = (p) => p.text('[data-ttl-part="under"]');
const posts = (p) => p.posts.map((x) => ({ url: x.url, body: x.body }));

const scenarios = {
  async askFilm() {
    const p = await opened(film());
    p.state.now = nowOf({ item: Object.assign(onItsWay('searching'), { group: 'way' }) });
    const button = main(p);
    await press(p, button);
    return { posts: posts(p), same: main(p) === button, button: primary(p).text,
      told: p.events.filter((e) => e.ref === 'tmdb-movie-77').map((e) => e.download_state),
      says: p.events.filter((e) => e.ref === 'tmdb-movie-77').map((e) => e.download_says).pop() };
  },

  // What each press asks for of a show: all of one not followed yet, the seasons of one that is.
  async askShow() {
    const out = {};
    for (const [name, held, tracked] of [['whole', [], false], ['followed', [], true]]) {
      const p = await opened(show(3, held, tracked));
      await press(p, main(p));
      out[name] = p.posts[0].body;
    }
    const p = await opened(show(3, [1], false));
    p.ctx.MM.title.seasons.open(2);
    await settle();
    await press(p, p.q('.sl-strip button'));
    out.one = p.posts[0].body;
    return out;
  },

  // More than five seasons at once are asked about first; an admin is told what they take.
  async askMany() {
    const gb = 1024 ** 3;
    const run = async (yes, admin) => {
      const asked = [];
      const p = await opened(show(13, [1, 2, 3, 4, 5, 6], false), { admin,
        routes: { '/api/watch/admin/title/tmdb-tv-90/size?seasons=7,8,9,10,11,12,13': { low: 7 * gb, high: 20 * gb, spare: 410 * gb } } });
      p.ctx.UIFeedback.confirm = (q) => { asked.push(q); return Promise.resolve(yes); };
      // The press for many seasons stands at the foot of their list.
      await press(p, p.q('.sa-pick'));
      const rest = () => p.doc.querySelector('.tl-rest');
      await press(p, rest());
      return { asked, sent: p.posts.length, busy: rest().getAttribute('aria-disabled') };
    };
    return { no: await run(false, false), yes: await run(true, true) };
  },

  // A viewer's page of a film somebody else asked for, and its press to be told of it by mail.
  async joins() {
    const item = (mine) => nowOf({ mail: 'on', mailed: mine, item: Object.assign(onItsWay('searching'), { group: 'way', mine }) });
    const p = await opened(film({ now: item(false) }), { posted: { '/api/search/download': { ok: true, joined: true, message: 'It is already on its way.' } } });
    const link = () => p.q('[data-ttl-part="under"]').querySelector('.ttl-link');
    const out = { way: main(p).getAttribute('href'), says: under(p), press: link().textContent };
    p.state.now = item(true);
    await press(p, link());
    return Object.assign(out, { sent: posts(p).length, then: under(p), after: main(p).getAttribute('href') });
  },

  async refused() {
    const refusal = (data) => Object.assign(new Error('x'), { status: 409, data });
    const p = await opened(film(), { posted: { '/api/search/download': refusal({ message: 'Deleted by an admin.' }) } });
    await press(p, main(p));
    const out = { said: under(p), retry: !!p.q('.ttl__retry'), button: primary(p).text };
    const q = await opened(film(), { posted: { '/api/search/download': refusal({ duplicate: true }) } });
    await press(q, main(q));
    out.twice = { said: under(q), toasts: q.toasts.length };
    return out;
  },

  // What `now` says has landed has the whole title read again, and the same button becomes Play.
  async arrival() {
    const data = film({ now: nowOf({ item: onItsWay('downloading') }) });
    const p = await opened(data);
    const button = main(p);
    const before = primary(p).text;
    p.state.now = nowOf({ library_ref: 'movie-120' });
    p.state.data = film({ in_library: true, library_ref: 'movie-120', download: null, now: p.state.now });
    p.routes['/api/watch/title/movie-120'] = () => Promise.resolve(copy(Object.assign({}, p.state.data, {
      ref: 'movie-120', play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } })));
    p.tick();
    await settle();
    return { before, after: primary(p).text, href: main(p).getAttribute('href'), same: main(p) === button };
  },

  async adminCard() {
    const p = await opened(film(), { admin: true, routes: { '/api/watch/admin/title/tmdb-movie-77': { ok: true } } });
    const out = { drawn: p.mounted.drawn > 0, wide: p.ttl().classList.contains('ttl--admin'),
      beside: p.q('.ttl__main').nextElementSibling.tagName };
    const q = await opened(film(), { admin: true });
    out.neither = q.ttl().classList.contains('ttl--admin');
    return out;
  },

  // An admin's facts, which come after the title and again after each change to it.
  async adminFacts() {
    const { titles, card } = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));
    const data = base(Object.assign(copy(titles.ttl_here_show.d), { now: copy(titles.ttl_here_show.now) }));
    data.seasons[0].selected = true;
    const facts = copy(card);
    facts.engine.seasons = [{ number: 1, wanted: true, id: '4401', bytes: 1, keep: null }];
    let send = null;
    const p = await opened(data, { admin: true, routes: {
      '/api/watch/title/show-1234/season/1': { key: '4401', episodes: [], missing: [] },
      '/api/watch/admin/title/show-1234': () => new Promise((resolve) => { send = () => resolve(copy(facts)); }),
    } });
    const kept = () => { const n = p.q('.sh__facts .kept'); return n && n.textContent; };
    const before = !!p.q('.sa-more');
    send();
    await settle();
    const out = { before, come: !!p.q('.sa-more') };
    const sheet = p.ctx.MM.title.sheet;
    const pick = p.q('.sa-pick');
    sheet.show({ id: 'keep', title: () => 'Keep', draw: (node) => {
      const button = p.doc.createElement('button');
      button.setAttribute('data-k', 'keep');
      button.textContent = p.ctx.MM.title.page.facts().keep.label;
      node.appendChild(button);
    } }, pick);
    const said = () => p.doc.querySelector('#title-sheet .tl-view button');
    said().focus();
    facts.engine.seasons[0].keep = { label: 'Kept for 30 days' };
    facts.keep = { state: 'none', label: '1 of 2 seasons kept' };
    p.ctx.MM.title.page.refresh();
    await settle();
    send();
    await settle();
    return Object.assign(out, { kept: kept(), sheet: said().textContent, focus: p.doc.activeElement === said(),
      stayed: p.q('.sa-pick') === pick });
  },

  // A film deleted from under its page stays as the title TMDB knows, with Get.
  // An admin's film that nobody follows yet: what there is to look after comes with the asking.
  async adminAsks() {
    const { card } = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));
    let known = false;
    const gone = Object.assign(new Error('none'), { status: 404 });
    const p = await opened(film(), { admin: true, manage: true, routes: {
      '/api/watch/admin/title/tmdb-movie-77': () => (known ? Promise.resolve(copy(card)) : Promise.reject(gone)),
    } });
    const shown = (sel) => { const n = p.q(sel); return !!n && !n.closest('[hidden]'); };
    const before = shown('.adm-card');
    known = true;
    p.state.now = nowOf({ tracked: true, item: onItsWay('searching') });
    await press(p, main(p));
    return { before, after: shown('.adm-card'), rows: shown('.adm-one') };
  },

  // The admin's card fails to load, and its Try again is pressed; the facts then come. And a press on the
  // card while the title is read again.
  async cardFocus() {
    const { card, titles } = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));
    const data = base(Object.assign(copy(titles.ttl_here_show.d), { now: copy(titles.ttl_here_show.now) }));
    let ok = false;
    const p = await opened(data, { admin: true, manage: true, routes: {
      '/api/watch/title/show-1234/season/1': { key: '4401', episodes: [], missing: [] },
      '/api/watch/admin/title/show-1234': () => (ok ? Promise.resolve(copy(card)) : Promise.reject(Object.assign(new Error('no'), { status: 500 }))),
    } });
    const at = () => { const a = p.doc.activeElement; return a === p.doc.body ? 'BODY' : a.getAttribute('data-k') || a.id || a.tagName; };
    const retry = p.q('.adm-card [data-k="retry"]');
    retry.focus();
    ok = true;
    click(p.doc, retry);
    const waiting = at();
    await settle();
    const come = at();
    const quality = p.q('.adm-card [data-k="quality"]');
    quality.focus();
    p.state.data = Object.assign(copy(data), { overview: 'Another text.' });
    p.ctx.MM.title.page.refresh();
    await settle();
    return { waiting, come, kept: at() };
  },

  async deleted() {
    const gone = base({ ref: 'movie-120', tmdb_ref: 'tmdb-movie-77', in_library: true, library_ref: 'movie-120',
      play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } });
    const p = await opened(gone, { admin: true, routes: { '/api/watch/title/tmdb-movie-77': film() } });
    delete p.routes['/api/watch/title/movie-120'];
    main(p).focus();
    p.ctx.MM.title.page.refresh();
    await settle();
    return { open: !p.ttl().hidden, hash: p.loc.hash, button: primary(p).text, focus: p.doc.activeElement.id };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out))).catch((err) => {
  process.stderr.write(String((err && err.stack) || err));
  process.exit(1);
});
