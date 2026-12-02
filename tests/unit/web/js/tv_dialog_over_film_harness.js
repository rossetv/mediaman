// A dialog of the TV app, open as the player takes the screen, in tv_harness.js's fake TV.
'use strict';
const { tv, ready, film, SCREENS, OK, RIGHT, BACK } = require('./tv_harness');

function app() {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ play: t.now || null });
  t.answers['app/home'] = { rows: [] };
  t.up = () => t.appDoc.getElementById('tva').className === 'tva on';
  t.focused = () => { const f = t.win.TV.focus.current(); return f && (f.id || f.textContent); };
  t.dialogs = () => t.appDoc.querySelectorAll('.tvx-dlg').length;
  return t;
}

const OPEN = {
  // Back on Home asks whether to leave.
  leave(t) { t.key(BACK); },
  // A box of the app's own, over a screen.
  layer(t) {
    const dim = t.appDoc.createElement('div');
    dim.className = 'tvx-dim';
    const box = dim.appendChild(t.appDoc.createElement('div'));
    box.className = 'tvx-dlg';
    const row = t.win.TV.focus.row(box);
    const b = row.appendChild(t.appDoc.createElement('button'));
    b.setAttribute('data-f', '');
    b.textContent = 'Cancel';
    t.win.TV.layer(dim, { focus: 0 });
  },
};

const PLAYS = {
  film: () => film(),
  error: () => film({ state: 'failed', url: null, error: 'unplayable' }),
  next: () => film({ state: 'upnext', url: null, upnext_in_s: 9, next: { season: 1, episode: 5, title: 'Windfall' } }),
};

const scenarios = {
  // A box is open on Home as a phone's play takes the TV; then the play ends.
  async over(how, what) {
    const t = app().run();
    await t.step(50);
    t.key(RIGHT);
    await t.step(20);
    OPEN[how](t);
    await t.step(50);
    const open = { dialogs: t.dialogs(), focused: t.focused() };
    t.now = PLAYS[what]();
    await t.step(1500);
    const playing = { up: t.up(), shown: t.win.MMTV.mode(), dialogs: t.dialogs(), dims: t.appDoc.querySelectorAll('.tvx-dim').length };
    t.now = null;
    await t.step(1500);
    const after = { up: t.up(), shown: t.win.MMTV.mode(), dialogs: t.dialogs(), focused: t.focused(), top: t.win.TV.screen.top() };
    // Back on Home asks once more, and Stay keeps the app.
    t.key(BACK);
    await t.step(50);
    const asked = { dialogs: t.dialogs(), focused: t.focused() };
    t.key(OK);
    await t.step(400);
    const stayed = { dialogs: t.dialogs(), up: t.up(), focused: t.focused() };
    return { open, playing, after, asked, stayed, errors: t.errors };
  },
  // A dialog is drawn in its first state and let go to its resting one; on Back it leaves with the button it was on still lit.
  async exit() {
    const t = app().run();
    await t.step(50);
    const over = t.appDoc.getElementById('tvx');
    const add = over.appendChild.bind(over);
    const drawn = [];
    over.appendChild = (node) => { drawn.push(node.className); return add(node); };
    t.win.TV.dialog({ title: 'Sure?', buttons: [{ label: 'Cancel' }, { label: 'Go' }] });
    await t.step(50);
    const dim = t.appDoc.querySelector('.tvx-dim');
    const open = { drawn, rests: dim.className };
    t.key(RIGHT);
    await t.step(20);
    t.key(BACK);
    await t.step(50);
    const lit = dim.querySelector('.is-kept');
    const going = { dim: dim.className, lit: lit && lit.textContent, ring: dim.querySelectorAll('.is-f').length };
    await t.step(400);
    return { open, going, gone: dim.parentNode === null, errors: t.errors };
  },
  // A dialog's button is pressed, and a film takes the TV before the browser answers with popstate.
  async pressed() {
    const t = app().run();
    await t.step(50);
    let went = 0;
    t.win.TV.dialog({ title: 'Stop what is playing?', buttons: [{ label: 'Play this', go() { went += 1; } }] });
    await t.step(50);
    // A slow browser: the popstate for the press comes only once the film is up.
    let asked = 0;
    t.win.history.back = () => { asked += 1; };
    t.key(OK);
    t.now = film();
    await t.step(1500);
    const first = { shown: t.win.MMTV.mode(), asked };
    t.hist.at -= 1;
    t.fireWin('popstate', { state: t.hist.entries[t.hist.at] });
    await t.step(50);
    t.now = null;
    await t.step(1500);
    return { first, went, after: { up: t.up(), dialogs: t.dialogs(), dims: t.appDoc.querySelectorAll('.tvx-dim').length, focused: t.focused() }, errors: t.errors };
  },
  // A dialog asked for once a film has the TV, as an answer to a press that came late.
  async late() {
    const t = app().run();
    await t.step(50);
    t.now = film();
    await t.step(1500);
    t.win.TV.dialog({ title: 'Stop what is playing?', buttons: [{ label: 'Cancel' }] });
    await t.step(50);
    const playing = { up: t.up(), dialogs: t.dialogs() };
    t.now = null;
    await t.step(1500);
    return { playing, after: { up: t.up(), dialogs: t.dialogs(), focused: t.focused() }, errors: t.errors };
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (e) => { console.error(e); process.exit(1); });
