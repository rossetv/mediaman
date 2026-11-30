// The TV app's top bar and pointer tip (static/js/tv/shell.js), in tv_harness.js's fake TV.
'use strict';
const { tv, ready, SCREENS, OK, RIGHT, BACK } = require('./tv_harness');

const UP = 38, DOWN = 40;

async function opened() {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = { rows: [] };
  t.answers.me = { ok: true, capabilities: { ai: false } };
  t.answers['app/search?q=abc&only=library'] = { library: [], elsewhere: [] };
  t.answers['app/search?q=abc'] = { library: [], elsewhere: [] };
  t.run();
  // The browser's focus is the app's document's, as in a page.
  Object.defineProperty(t.win.document, 'activeElement', { get: () => t.appDoc.activeElement, set(v) { t.appDoc.activeElement = v; }, configurable: true });
  await t.step(50);
  t.go = async (...keys) => { for (const k of keys) { t.key(k); await t.step(20); } };
  t.focused = () => { const f = t.win.TV.focus.current(); return f && f.id; };
  return t;
}

const scenarios = {
  // Search opened from its tab by the remote, left with a Back key, with or without letters typed:
  // the focus comes back to the tab, drawn as focused, and Down goes on to Home.
  async backFromSearch(code, typed) {
    const t = await opened();
    await t.go(UP, RIGHT, OK);
    await t.step(400);
    const field = t.appDoc.querySelector('.tv-search input');
    if (typed) {
      field.value = 'abc';
      field.listeners.input.forEach((fn) => fn({}));
      await t.step(700);
    }
    const onSearch = t.win.TV.screen.top();
    for (let i = 0; i < 3 && t.win.TV.screen.top() !== 'home'; i += 1) {
      t.key(Number(code));
      await t.step(400);
    }
    const tab = t.appDoc.getElementById('tva-search');
    const back = { top: t.win.TV.screen.top(), focused: t.focused(), drawn: tab.classList.contains('is-f'), lit: tab.classList.contains('is-on') };
    await t.go(DOWN);
    return { onSearch, back, down: t.focused(), errors: t.errors };
  },
  // A click that opens a screen while the tip is new leaves it up; once read, the next screen puts it away.
  async tipCarried() {
    const t = await opened();
    const tips = () => t.appDoc.querySelectorAll('.tvx-tip').length;
    t.hover(t.appDoc.body, 10, 500);
    t.hover(t.appDoc.body, 40, 500);
    const shown = tips();
    t.appDoc.getElementById('h2').click();
    await t.step(300);
    const early = { top: t.win.TV.screen.top(), tips: tips() };
    await t.step(3000);
    t.key(BACK);
    await t.step(400);
    return { shown, early, later: { top: t.win.TV.screen.top(), tips: tips() }, errors: t.errors };
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (e) => { console.error(e); process.exit(1); });
