// Dialogs opened from a title, on the page watch_detail_harness.js builds. Usage: node title_dialogs_harness.js <scenario>
'use strict';
const fs = require('fs');
const Module = require('module');
const path = require('path');

/* The other harness's page and helpers, without the run of a scenario of its own. */
const file = path.resolve(__dirname, '../js/watch_detail_harness.js');
const shared = new Module(file);
shared.filename = file;
const [source] = fs.readFileSync(file, 'utf8').split('scenarios[process.argv[2]]()');
shared._compile(source + '\nmodule.exports = { load, openCard, settle, LIB_SHOW, LIB_MOVIE, FACTS };', file);
const { build, click } = require('../js/fake_dom');
const { load, openCard, settle, LIB_SHOW, LIB_MOVIE, FACTS } = shared.exports;

const SHOW_FACTS = { ...FACTS, actions: { keep_wrapper: { id: '3010', is_tv: true, show_rk: '300' }, delete: { kind: 'show', show_rk: '300', title: 'Brightwater' } } };

/* An admin's title, opened from its card, with a dialog open from its Delete. */
async function asked() {
  const p = load({
    admin: true, adminApi: { pickSeasonDelete() {}, confirmDelete() {} },
    routes: { '/api/watch/title/show-300': LIB_SHOW, '/api/watch/admin/title/show-300': SHOW_FACTS,
      '/api/watch/title/movie-120': LIB_MOVIE, '/api/watch/admin/title/movie-120': FACTS },
  });
  p.run();
  const dialog = p.doc.createElement('div');
  dialog.id = 'asked';
  p.doc.body.appendChild(dialog);
  p.closed = 0;
  p.close = () => { p.closed++; p.ctx.ModalA11y.onClosed('asked'); };
  p.ctx.ModalA11y.register('asked', p.close);
  await openCard(p, 'show-300');
  p.ask = () => { p.q('[data-ttl-act="primary"]').focus(); p.ctx.ModalA11y.onOpened('asked'); dialog.focus(); };
  p.at = () => { const a = p.doc.activeElement; return a.getAttribute('data-ttl-act') || a.getAttribute('data-title-ref') || a.id || a.tagName; };
  return p;
}

/* A film, or the last season of a show, deleted from its title page, with the cards of it the
   page holds; their links name it by its *form* of address: 'old' (/watch/movie/120) or 'path'. */
async function deleted(form) {
  const out = {};
  for (const [ref, del] of [['movie-120', { action: 'delete', id: '120' }], ['show-300', { action: 'delete', id: '3010', showRk: '300' }]]) {
    const p = await asked();
    const card = (id, attrs, ...more) => ['article', { class: 'watch-card', id }, ['a', { class: 'watch-card__link', ...attrs }, ...more]];
    const key = ref.split('-')[1];
    const at = (k, season) => (form === 'old'
      ? '/watch/' + ref.split('-')[0] + '/' + k + (season ? '?season=' + season : '')
      : (ref === 'movie-120' ? '/movie/brightwater-2019-' : '/show/the-coast-') + k + (season ? '/season-' + season : ''));
    const path = at(key);
    const tmdb = ref === 'movie-120' ? 'tmdb-movie-77' : 'tmdb-tv-77';
    const named = ['span', { class: 'watch-card__title' }, 'Glass Coast'];
    const taken = [];
    p.doc.body.appendChild(build(p.doc, ['section', { class: 'watch-row' },
      card('own', { href: at(key, 2), 'data-title-ref': ref }), card('other', { href: at(key + '9'), 'data-title-ref': ref + '9' })]));
    p.doc.body.appendChild(build(p.doc, ['section', { class: 'watch-row' },
      card('trending', { href: path, 'data-title-ref': tmdb, 'data-in-library': '' }, named, ['span', { class: 'watch-badge watch-badge--in' }, 'Ready to watch']),
      card('pick', { href: path, 'data-title-ref': ref, 'data-tmdb-id': '77', 'data-in-library': '' }, named, ['span', { class: 'watch-badge watch-badge--in' }, 'Ready to watch'])]));
    p.doc.body.appendChild(build(p.doc, ['article', { class: 'watch-card', id: 'continue', 'data-dismiss-ref': ref }, ['a', { class: 'watch-card__link', href: '/watch/play/9' }]]));
    p.ctx.MMWatch.keep.fromRow = (c) => { if (c.id) taken.push(c.id); return { focus: p.doc.getElementById('other') }; };
    p.ctx.history.back();
    await settle();
    click(p.doc, p.doc.getElementById('own').querySelector('a'));
    await settle();
    delete p.routes['/api/watch/title/' + ref];
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', ...del } }));
    await settle();
    out[ref] = { taken, at: p.at(), badges: p.doc.querySelectorAll('.watch-badge--in').length,
      links: ['trending', 'pick'].map((id) => { const a = p.doc.getElementById(id).querySelector('a'); return [a.getAttribute('data-title-ref'), a.getAttribute('href')]; }) };
  }
  return out;
}

const scenarios = {
  async back() {
    const p = await asked();
    p.ask();
    p.ctx.history.back();
    const out = { closed: p.closed, inert: p.doc.documentElement.descendants().some((n) => n.inert), at: p.at() };
    p.ctx.history.go(1);
    await settle();
    out.forward = p.at();
    return out;
  },
  // A film, or the last season of a show, deleted from its title page.
  async deleted() { return deleted('old'); },
  // The same, its cards' links naming each title by its path.
  async deletedByPath() { return deleted('path'); },
  // The same as the title was closed while it was being deleted; then Forward to it, with the banner of it.
  async deletedAfterClosing() {
    const out = {};
    for (const [ref, del] of [['movie-120', { action: 'delete', id: '120' }], ['show-300', { action: 'delete', id: '3010', showRk: '300' }]]) {
      const p = await asked();
      p.ctx.history.back();
      await settle();
      p.doc.body.appendChild(build(p.doc, ['section', { class: 'watch-banner', id: 'banner' }, ['a', { 'data-title-ref': ref }, 'Details']]));
      p.doc.body.appendChild(build(p.doc, ['section', { class: 'watch-row' }, ['article', { class: 'watch-card', id: 'own' }, ['a', { class: 'watch-card__link', 'data-title-ref': ref }]]]));
      const taken = [];
      p.ctx.MMWatch.keep.fromRow = (c) => { taken.push(c.id); return { focus: null }; };
      p.ctx.MMWatch.keep.foldAway = (n) => { taken.push(n.id); };
      click(p.doc, p.doc.getElementById('own').querySelector('a'));
      await settle();
      p.ctx.history.back();
      await settle();
      delete p.routes['/api/watch/title/' + ref];
      p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', ...del } }));
      await settle();
      p.ctx.history.go(1);
      await settle();
      out[ref] = { taken: taken.filter(Boolean), at: p.at(), forward: p.text('.ttl__failed-why') };
    }
    return out;
  },
  // The banner of a deleted title, with the page scrolled past it.
  async bannerAbove() {
    const p = await asked();
    p.ctx.history.back();
    await settle();
    p.ctx.scrollY = 977;
    p.ctx.MMWatch.detail.open('movie-120', {});
    await settle();
    const banner = p.doc.body.appendChild(build(p.doc, ['section', { class: 'watch-banner' }, ['a', { 'data-title-ref': 'movie-120' }, 'Details']]));
    const rows = p.doc.body.appendChild(build(p.doc, ['div', {}]));
    rows.getBoundingClientRect = () => ({ top: banner.isConnected ? -100 : -536 });
    const out = { folded: 0, by: [] };
    p.ctx.MMWatch.keep.foldAway = () => { out.folded++; };
    p.ctx.MMWatch.keep.fromRow = () => ({ focus: null });
    p.ctx.scrollBy = (o) => { out.by.push(o.top); p.ctx.scrollY += o.top; };
    p.ctx.scrollTo = (o) => { p.ctx.scrollY = o.top; };
    delete p.routes['/api/watch/title/movie-120'];
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', action: 'delete', id: '120' } }));
    await settle();
    return { ...out, at: p.ctx.scrollY, closed: p.loc.hash === '', there: banner.isConnected };
  },
  // Deleted from its card among the search results: two of them, then the last.
  async deletedResult() {
    const p = await asked();
    p.ctx.history.back();
    await settle();
    const card = (ref) => ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link', 'data-title-ref': ref, id: ref }]];
    const grid = p.doc.body.appendChild(build(p.doc, ['div', {}, ['div', { 'data-results-head': 'lib' }, ['span', { class: 'results-group__count' }, '2 titles']], card('movie-120'), card('movie-9')]));
    p.ctx.MMWatch.keep.fromRow = () => ({ focus: null });
    const out = [];
    for (const id of ['120', '9']) {
      p.routes['/api/watch/title/movie-9'] = { ...LIB_MOVIE, library_ref: 'movie-9' };
      p.routes['/api/watch/admin/title/movie-9'] = FACTS;
      click(p.doc, p.doc.getElementById('movie-' + id));
      await settle();
      delete p.routes['/api/watch/title/movie-' + id];
      p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', action: 'delete', id } }));
      await settle();
      out.push([grid.textContent, p.at()]);
    }
    return out;
  },
  // Deleted while the search shows it as the best match, with a card of it in a group.
  async deletedMatch() {
    const p = await asked();
    p.ctx.history.back();
    await settle();
    const card = ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link', 'data-title-ref': 'movie-120', id: 'movie-120' }]];
    p.doc.body.appendChild(build(p.doc, ['div', {}, ['div', { class: 'results-top', 'data-result-ref': 'movie-120' }], ['div', { class: 'results-group' }, card]]));
    const dropped = [];
    p.ctx.MMWatch.search = { drop: (node) => { dropped.push(node.getAttribute('class')); node.remove(); return null; } };
    click(p.doc, p.doc.getElementById('movie-120'));
    await settle();
    delete p.routes['/api/watch/title/movie-120'];
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', action: 'delete', id: '120' } }));
    await settle();
    return dropped.sort();
  },
  // Back to the title before.
  async backToTitle() {
    const p = await asked();
    p.ctx.MMWatch.detail.open('movie-120', {});
    await settle();
    p.ask();
    p.ctx.history.back();
    await settle();
    return { closed: p.closed, title: p.text('#ttl-title'), in: p.ttl().contains(p.doc.activeElement) };
  },
};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
