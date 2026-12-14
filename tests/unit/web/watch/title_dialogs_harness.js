// Dialogs opened from a title, on the page watch_detail_harness.js builds. Usage: node title_dialogs_harness.js <scenario>
'use strict';
const fs = require('fs');
const Module = require('module');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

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
  p.ask = () => { p.q('[data-ttl-act="admin-delete"]').focus(); p.ctx.ModalA11y.onOpened('asked'); dialog.focus(); };
  p.at = () => { const a = p.doc.activeElement; return a.getAttribute('data-ttl-act') || a.getAttribute('data-title-ref') || a.id || a.tagName; };
  return p;
}

/* Add a language from a film's page and from a show's: what it says each has, and what its
   audio first looks for. */
async function addLanguage(ref, key, onward, subs) {
  const { p, box } = await openAdd(ref, key, subs);
  const out = { foot: box.querySelector('.player-av-foot-text').textContent };
  const all = box.querySelector('.player-av-foot [aria-expanded]');
  if (all) {
    out.all = [all.textContent, all.getAttribute('aria-expanded')];
    click(p.doc, all);
    await settle();
    out.shown = [box.querySelector('.player-av-foot-text').textContent, box.querySelectorAll('.player-av-langs li').map((li) => li.textContent), all.hidden];
  }
  click(p.doc, box.querySelectorAll('.lp-more')[1]);
  await settle();
  out.lede = box.querySelector('.lp-lede').textContent;
  click(p.doc, box.querySelector('.lp-opt[data-code="pt"]'));
  p.tick();
  await settle();
  out.search = p.gets.filter((u) => /\/audio\?/.test(u));
  if (onward) await onward(p, box, out);
  return out;
}

/* The page with Add a language open on it. */
async function openAdd(ref, key, subs, audio) {
  const tracks = { audio: '1', subtitle: null, remembered: false, defaults: {},
    audio_tracks: audio || [{ id: '1', language: 'en', commentary: false }],
    subtitle_tracks: (subs || ['es']).map((language, i) => ({ id: String(i + 2), language: language, forced: false })) };
  const langs = [{ code: 'en', name: 'English', native: 'English' }, { code: 'pt', name: 'Portuguese', native: 'Português' }];
  const p = load({ routes: {
    '/api/watch/title/show-300': LIB_SHOW, '/api/watch/title/movie-120': LIB_MOVIE,
    ['/api/watch/tracks/' + key]: tracks,
    ['/api/watch/languages/' + key]: { languages: langs, recent: [], household_subtitles: [], household_audio: [], copies: [], season: 2 },
    ['/api/watch/languages/' + key + '/audio?language=pt&scope=movie']: { service: 'Radarr', have: { languages: ['en'] },
      found: [{ languages: ['pt', 'en'], quality: 'Bluray-1080p', size_bytes: 2.4e9, age_days: 30, indexer: 'Nyaa', season_pack: false, loses: [] }] },
  }, posted: {
    ['/api/watch/languages/' + key + '/audio']: { copies: [{ id: 1, language: 'pt', scope: 'movie', status: 'waiting', progress: null, minutes_left: null, release_languages: ['pt', 'en'], quality: 'Bluray-1080p' }] },
  } });
  p.run();
  ['watch/tracks.js', 'watch/languages.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), p.ctx));
  if (!p.doc.querySelector('[data-title-ref="' + ref + '"]')) {
    p.doc.body.appendChild(build(p.doc, ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link', href: '/watch/movie/120', 'data-title-ref': ref }]]));
  }
  await openCard(p, ref);
  await settle();
  const add = p.q('.lp-langs-add');
  click(p.doc, add);
  await settle();
  return { p, box: p.ttl().querySelector('.player-av') };
}

/* A film's Languages line whose tracks come with *answers* in turn, each an answer or the status
   it fails with: what the line shows after each, and its button pressed between them. */
async function languagesAnswering(answers) {
  const tracks = { audio: '1', subtitle: null, remembered: false, defaults: {},
    audio_tracks: [{ id: '1', language: 'en', commentary: false }], subtitle_tracks: [{ id: '2', language: 'es', forced: false }] };
  const p = load({ routes: { '/api/watch/title/movie-120': LIB_MOVIE } });
  const { APIError } = p.ctx.MM.api;
  p.asked = 0;
  p.routes['/api/watch/tracks/120'] = () => {
    p.asked++;
    const next = answers.shift();
    return typeof next === 'number' ? Promise.reject(new APIError(next, 'failed')) : Promise.resolve(JSON.parse(JSON.stringify(tracks)));
  };
  p.run();
  ['watch/tracks.js', 'watch/languages.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), p.ctx));
  const real = p.ctx.MM.tracks.create;
  p.ctx.MM.tracks.create = (o) => { p.pick = o.pick; return real(o); };
  p.ctx.UIFeedback.error = (message) => p.toasts.push({ error: message });
  p.doc.body.appendChild(build(p.doc, ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link', href: '/watch/movie/120', 'data-title-ref': 'movie-120' }]]));
  await openCard(p, 'movie-120');
  await settle();
  const seen = () => {
    const line = p.q('.lp-langs');
    const again = line.querySelector('.lp-langs-again');
    return { shown: !line.hidden, words: line.querySelector('.lp-langs-words').textContent,
      add: !line.querySelector('.lp-langs-add').hidden, again: !!again && !again.hidden };
  };
  const out = [seen()];
  while (answers.length && out[out.length - 1].again) {
    const again = p.q('.lp-langs-again');
    again.focus();
    click(p.doc, again);
    await settle();
    out.push(Object.assign(seen(), { focus: p.doc.activeElement.className }));
  }
  return { p, out };
}

/* Asked for from the film's page: what its card says, and where its back and Done go. */
async function onwayFromPage(p, box, out) {
  const tick = async () => { p.tick(); await settle(); p.tick(); await settle(); };
  await tick();
  click(p.doc, box.querySelector('.lp-ver'));
  await tick();
  click(p.doc, box.querySelector('.lp-act.player-pill--primary'));
  await tick();
  out.onway = { back: box.querySelector('.lp-back').getAttribute('aria-label'), facts: box.querySelectorAll('.lp-facts li').map((li) => li.textContent) };
  click(p.doc, box.querySelector(out.leave));
  await tick();
  out.after = box.getAttribute('aria-label');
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
    if (ref === 'show-300') delete p.routes['/api/watch/title/show-300'];
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', ...del } }));
    await settle();
    out[ref] = { taken, at: p.at(), badges: p.doc.querySelectorAll('.watch-badge--in').length,
      links: ['trending', 'pick'].map((id) => { const a = p.doc.getElementById(id).querySelector('a'); return [a.getAttribute('data-title-ref'), a.getAttribute('href')]; }) };
  }
  return out;
}

const scenarios = {
  async languagesFailed() {
    return { failedTwice: (await languagesAnswering([503, 503, 'ok'])).out, gone: (await languagesAnswering([404])).out,
      goneOnRetry: (await languagesAnswering([503, 404])).out };
  },
  // Try again pressed twice before the first answer comes.
  async languagesAgainTwice() {
    const { p } = await languagesAnswering([503]);
    p.routes['/api/watch/tracks/120'] = () => { p.asked++; return new Promise(() => {}); };
    const again = p.q('.lp-langs-again');
    click(p.doc, again);
    click(p.doc, again);
    await settle();
    return { asked: p.asked };
  },
  async languagesResetRefused() {
    const { p } = await languagesAnswering(['ok']);
    p.ctx.MM.api.delete = () => Promise.reject(new p.ctx.MM.api.APIError(503, 'failed'));
    p.pick({ reset: true });
    await settle();
    return { toasts: p.toasts };
  },
  async languages() {
    return { film: await addLanguage('movie-120', '120'), show: await addLanguage('show-300', '41') };
  },
  /* Audio tracks with no language code: named by Plex's language name or the track's label, or
     by nothing at all; with no subtitles and with two. */
  async languagesUnmarked() {
    const said = async (audio, subs) => {
      const { p, box } = await openAdd('movie-120', '120', subs, [Object.assign({ id: '1', language: null, commentary: false }, audio)]);
      return [p.q('.lp-langs-words').textContent, box.querySelector('.player-av-foot-text').textContent];
    };
    return { label: await said({ label: 'English' }, []), named: await said({ language_name: 'Français', label: 'Track 1' }, ['en']),
      none: await said({ label: 'Track 1' }, ['en', 'es']), bare: await said({}, []) };
  },
  // Ten audio languages, a commentary among them, and seven subtitles: each counted.
  async languagesManyAudio() {
    const audio = ['en', 'fr', 'es', 'de', 'ja', 'it', 'pt', 'pl', 'ru', 'ko'].map((language, i) => ({ id: String(i + 20), language: language, commentary: false }));
    audio.push({ id: '40', language: 'nl', commentary: true });
    const { p } = await openAdd('movie-120', '120', ['en', 'fr', 'de', 'es', 'it', 'pt', 'nl'], audio);
    const few = await openAdd('movie-120', '120', ['en'], audio.slice(0, 3));
    return [p.q('.lp-langs-words').textContent, few.p.q('.lp-langs-words').textContent];
  },
  /* Try again pressed from the keyboard: the line as it waits on the answer, and then as it has it. */
  async languagesRetryWaits() {
    const { p } = await languagesAnswering([503]);
    let answer;
    p.routes['/api/watch/tracks/120'] = () => new Promise((resolve) => { answer = resolve; });
    const line = p.q('.lp-langs');
    const again = p.q('.lp-langs-again');
    again.focus();
    click(p.doc, again);
    const seen = () => ({ busy: line.getAttribute('aria-busy'), words: line.querySelector('.lp-langs-words').textContent,
      bar: !!line.querySelector('.lp-langs-skel'), again: !again.hidden, focus: p.doc.activeElement.className });
    const waiting = seen();
    answer({ audio: '1', subtitle: null, remembered: false, defaults: {}, audio_tracks: [{ id: '1', language: 'en', commentary: false }], subtitle_tracks: [] });
    await settle();
    return { waiting, came: seen() };
  },
  async languagesMany() {
    return addLanguage('movie-120', '120', null, ['en', 'fr', 'de', 'es', 'it', 'pt', 'en']);
  },
  /* Show all pressed from the keyboard, in a browser that takes the focus from a button as it is
     hidden; then Escape. */
  async languagesShowAllKeys() {
    const { p, box } = await openAdd('movie-120', '120', ['en', 'fr', 'de', 'es', 'it', 'pt']);
    const all = box.querySelector('.player-av-foot [aria-expanded]');
    let hidden = false;
    Object.defineProperty(all, 'hidden', { get: () => hidden, set(v) { hidden = v; if (v && p.doc.activeElement === all) all.blur(); } });
    all.focus();
    click(p.doc, all, { detail: 0 });
    await settle();
    const at = p.doc.activeElement;
    const out = { at: at.className, list: box.querySelectorAll('.player-av-langs li').map((li) => li.textContent) };
    const e = { key: 'Escape', target: at, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; } };
    for (let a = at; a && !e.stopped; a = a.parentNode) (a.listeners.keydown || []).forEach((fn) => fn(e));
    await settle();
    out.open = box.isConnected && !box.classList.contains('is-leaving');
    return out;
  },
  async languagesAsked() {
    const leave = (how) => (p, box, out) => { out.leave = how; return onwayFromPage(p, box, out); };
    return { back: await addLanguage('movie-120', '120', leave('.lp-back')), done: await addLanguage('movie-120', '120', leave('.lp-acts .lp-act')) };
  },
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
      p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', action: 'delete', id } }));
      await settle();
      out.push([grid.textContent, p.at()]);
    }
    return out;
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
  // The facts are drawn anew while the dialog is open, with the Delete and then without it.
  async redrawn() {
    const out = [];
    const p = await asked();
    p.ask();
    for (const del of [SHOW_FACTS.actions.delete, null]) {
      p.routes['/api/watch/admin/title/show-300'] = { ...SHOW_FACTS, actions: { ...SHOW_FACTS.actions, delete: del } };
      p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', action: 'show', id: '3010', showRk: '300' } }));
      await settle();
      p.close();
      out.push([p.at(), p.doc.activeElement.isConnected]);
      if (del) p.ask();
    }
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
