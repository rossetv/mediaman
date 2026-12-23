// Runs the real title/more.js with watch/languages.js and watch/tracks.js against the fake DOM: the
// line that says a film's languages, and the More sheet of an episode. The page's sheet and the
// chooser are stand-ins. Usage: node title_more_line_harness.js <scenario>; prints one outcome as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, settle } = require('../js/fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const track = (language, more) => Object.assign({ language }, more);
const ENGLISH = { audio_tracks: [track('en')], subtitle_tracks: [] };

/* Each read of a title's tracks waits to be answered, or refused with a status, by the scenario. */
function page() {
  const doc = makeDocument();
  const reads = [];
  const choosers = [];
  doc.dispatchEvent = () => {};
  const ctx = {
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    document: doc, Promise, Array, Object, String, Math, Date, Intl, encodeURIComponent,
    setTimeout: () => 0, clearTimeout: () => {}, addEventListener() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  ctx.MM.api = {
    get: (url) => (url.includes('/tracks/')
      ? new Promise((resolve, reject) => reads.push({ url, resolve, reject }))
      : Promise.resolve({ step: null, reason: null, tried: false })),
  };
  ['watch/tracks.js', 'watch/languages.js', 'watch/another-copy.js', 'title/more.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const picks = [];
  ctx.MM.tracks.create = (opts) => {
    let state = null;
    picks.push(opts.pick);
    return { set: (s) => { state = s; }, close() {}, openLanguages: () => choosers.push(state), isOpen: () => true };
  };
  const pane = doc.body.appendChild(doc.createElement('div'));
  const sheet = { view: null, closed: 0 };
  const render = () => { if (!sheet.view) return; pane.textContent = ''; sheet.view.draw(pane); };
  ctx.MM.title.sheet = {
    show: (view) => { sheet.view = view; render(); },
    push() {}, holdBack() {}, letBack() {}, render,
    close: () => { sheet.closed++; sheet.view = null; },
  };
  const press = async (b) => { b.focus(); b.listeners.click.forEach((fn) => fn({ stopPropagation() {}, detail: 1 })); await settle(); };
  const answer = async (data) => { reads[reads.length - 1].resolve(data); await settle(); };
  const refuse = async (status) => { reads[reads.length - 1].reject({ status }); await settle(); };
  return { doc, ctx, pane, sheet, reads, choosers, picks, press, answer, refuse };
}

const film = (p) => p.doc.body.appendChild(p.ctx.MM.title.more.line({ key: '42', title: 'Quarry', episode: null }));

const scenarios = {
  async counted() {
    const p = page();
    const say = (audio, subs) => p.ctx.MM.languages.line({ audio_tracks: audio, subtitle_tracks: subs });
    const subs = (...codes) => codes.map((c) => track(c));
    return [
      say([...subs('en', 'fr', 'es', 'de', 'en'), track('pt', { commentary: true })], [...subs('en', 'fr', 'es'), track('it', { forced: true })]),
      say(subs('en', 'fr'), subs('en', 'fr', 'es', 'de')),
      say(subs('en'), subs('fr', 'fr')),
    ];
  },

  async unmarked() {
    const p = page();
    const say = (t) => p.ctx.MM.languages.line({ audio_tracks: [t], subtitle_tracks: [] });
    return [say({ label: 'Track 1' }), say({ label: 'Unknown (AAC Stereo)' }), say({ language_name: 'Klingon', label: 'Track 1' })];
  },

  async loading() {
    const p = page();
    const line = film(p);
    const before = line.textContent;
    await p.answer(ENGLISH);
    return { before, after: line.textContent };
  },

  async tryAgain() {
    const p = page();
    const line = film(p);
    await p.refuse(503);
    const failed = line.textContent;
    await p.press(line);
    const waiting = { words: line.textContent, asked: p.reads.length, failed: line.classList.contains('is-failed') };
    await p.press(line);
    const askedTwice = p.reads.length;
    await p.answer(ENGLISH);
    return { failed, waiting, askedTwice, came: line.textContent, focused: p.doc.activeElement === line };
  },

  /* What the chooser has a person pick, or put back to their defaults, is kept for them. */
  async kept() {
    const p = page();
    const sent = [];
    const toasts = [];
    let refused = false;
    const send = (method, url, body) => {
      sent.push([method, url, body || null]);
      return refused ? Promise.reject({ status: 503 }) : Promise.resolve({ audio_tracks: [track('fr')], subtitle_tracks: [] });
    };
    p.ctx.MM.api.put = (url, body) => send('PUT', url, body);
    p.ctx.MM.api.delete = (url) => send('DELETE', url);
    p.ctx.UIFeedback = { success: (m) => toasts.push(['kept', m]), error: (m) => toasts.push(['refused', m]) };
    const line = film(p);
    await p.answer(ENGLISH);
    await p.press(line);
    p.picks[0]({ audio: '7' });
    await settle();
    const after = line.textContent;
    refused = true;
    p.picks[0]({ reset: true });
    await settle();
    return { sent, after, still: line.textContent, refused: toasts.filter((t) => t[0] === 'refused').map((t) => t[1]), kept: toasts.length - 1 };
  },

  async notInPlex() {
    const p = page();
    const line = film(p);
    await p.refuse(404);
    return line.textContent;
  },

  async episode() {
    const open = async (file) => {
      const p = page();
      const opener = p.doc.body.appendChild(p.doc.createElement('button'));
      const item = { key: '7002', title: 'Harbour Lights', episode: { number: 2, title: 'Low Water' } };
      if (file) item.file = { sub: 'HD 1080p · 2.6 GB', open: (row) => { p.opened = row.getAttribute('data-k'); } };
      p.ctx.MM.title.more.open(item, opener);
      await settle();
      await p.answer(ENGLISH);
      return p;
    };
    const rows = (p) => p.pane.querySelectorAll('.play-on__row').map((r) => [r.querySelector('b').textContent, r.querySelector('small').textContent]);
    const admin = await open(true);
    const out = { head: admin.sheet.view.title(), read: admin.reads[0].url, admin: rows(admin) };
    await admin.press(admin.pane.querySelector('[data-k="file"]'));
    out.file = admin.opened;
    await admin.press(admin.pane.querySelector('[data-k="lang"]'));
    await admin.answer(ENGLISH);
    out.chooser = admin.choosers.map((s) => [s.key, s.title, s.series]);
    out.sheetClosed = admin.sheet.closed;
    out.viewer = rows(await open(false)).map((r) => r[0]);
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out))).catch((err) => {
  process.stderr.write(String((err && err.stack) || err));
  process.exit(1);
});
