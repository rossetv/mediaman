// Runs the real watch/languages.js against the fake DOM with a scripted server: what the chooser's
// language views show as the server answers or fails. Usage: node languages_harness.js <scenario>;
// prints the scenario's observations as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, settle } = require('../js/fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* *gets*: what each ask of GET /api/watch/languages/<key> answers, in turn (the last for ever);
   'down' is no answer. */
function page(gets) {
  const doc = makeDocument();
  const host = doc.body.appendChild(doc.createElement('div'));
  const ctx = {
    document: doc, Promise, Array, Object, String, Math, encodeURIComponent,
    setTimeout: () => 0, clearTimeout: () => {}, requestAnimationFrame: () => 0,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  let asked = 0;
  ctx.MM.api = {
    get() {
      const one = gets[Math.min(asked++, gets.length - 1)];
      if (one && one.refused) return Promise.reject(Object.assign(new Error('refused'), one.refused));
      return one === 'down' ? Promise.reject(Object.assign(new Error('down'), { status: 0 })) : Promise.resolve(one);
    },
  };
  ctx.MM.tracks = { fadeEnds() {}, langWords: (c) => c, nameIn: (c) => c };
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/languages.js'), 'utf8'), ctx);
  const views = [];
  const langs = ctx.MM.languages.create({
    key: '42',
    state: () => ({ audio_tracks: [], subtitle_tracks: [] }),
    push: (v) => { views.push(v); host.textContent = ''; host.appendChild(v.el); },
    settle: (fn) => fn(), fit() {}, isOpen: () => true, busy: () => false, back() {}, home() {}, close() {},
  });
  return { doc, host, langs, views };
}

const press = (b) => b.listeners.click.forEach((fn) => fn({ stopPropagation() {} }));

/* What the language list shows: the skeleton, the failure with its buttons, or the languages. */
function listShows(p) {
  return { ...listOnly(p), at: p.doc.activeElement.className, says: p.host.querySelector('.lp-input').placeholder };
}

function listOnly(p) {
  const list = p.host.querySelector('.lp-list');
  if (list.querySelector('.lp-skel-row')) return { shows: 'loading' };
  const box = list.querySelector('.lp-empty');
  if (box) {
    const acts = box.querySelectorAll('.lp-act');
    return { shows: 'failed', buttons: acts.map((b) => b.textContent), focused: acts.includes(p.doc.activeElement) };
  }
  return { shows: 'languages', codes: list.querySelectorAll('.lp-opt').map((o) => o.getAttribute('data-code')) };
}

const LANGS = { languages: [{ code: 'fr', name: 'French', native: 'Français' }], copies: [] };

const scenarios = {
  /* The list fails, then fails again after each Try again, then loads. */
  async tryAgain() {
    const p = page(['down', 'down', 'down', LANGS]);
    press(p.langs.subtitleRows()[0]);
    await settle();
    const steps = [listShows(p)];
    for (let i = 0; i < 3; i++) {
      const again = p.host.querySelector('.lp-act');
      if (!again) break;
      press(again);
      steps.push(listShows(p));
      await settle();
      steps.push(listShows(p));
    }
    return steps;
  },

  /* A copy on its way says how long it has left. */
  async left() {
    const out = {};
    for (const minutes of [0, 45, 60, 340]) {
      const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'downloading', progress: 40, minutes_left: minutes }] }]);
      p.langs.opened();
      await settle();
      out[minutes] = p.langs.audioRows()[0].querySelector('.lp-left').textContent;
    }
    return out;
  },

  /* A stuck copy says who will not put it in place. */
  async stuck() {
    const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'stuck', progress: 99 }] }]);
    p.langs.opened();
    await settle();
    return p.langs.audioRows()[0].querySelector('.lp-state').textContent;
  },

  /* Of two copies found only the second waits for room: what its card, and what the question before
     it is asked for, say. */
  async waitsForRoom() {
    const copy = (waits) => ({ languages: ['fr'], quality: '1080p', size_bytes: 1e9, age_days: 1, indexer: 'one', season_pack: false, loses: [], waits });
    const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'failed' }] },
      { have: { languages: ['en'] }, found: [copy(false), copy(true)] }]);
    p.langs.opened();
    await settle();
    press(p.langs.audioRows()[0]);
    await settle();
    const cards = p.host.querySelectorAll('.lp-ver');
    const said = cards.map((c) => c.textContent);
    press(cards[1]);
    await settle();
    return { cards: said, facts: p.host.querySelector('.lp-facts').textContent };
  },

  /* A copy search that fails says so in the server's words, else that mediaman did not answer. */
  async searchFails() {
    const out = {};
    const told = { status: 409, error: 'not_ready', data: { error: 'not_ready', message: 'Not ready yet.' } };
    const silent = { status: 502, error: 'unreachable', data: { error: 'unreachable' } };
    for (const [name, refused] of [['silent', silent], ['told', told]]) {
      const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'failed' }] }, { refused }]);
      p.langs.opened();
      await settle();
      press(p.langs.audioRows()[0]);
      await settle();
      const box = p.host.querySelector('.lp-empty');
      out[name] = [box.querySelector('.lp-empty-title').textContent, box.querySelector('.lp-empty-line').textContent];
    }
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
