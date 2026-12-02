// The TV app's Settings and Who's watching when the server fails an answer they ask for: the
// switches' first read, and `me`, which names the people. Run beside the real tv.js and the app's
// files under node, as tv_harness.js does.
// Usage: node --expose-internals tv_people_refresh_harness.js <scenario>
'use strict';
const { tv, ready, SCREENS, OK, BACK } = require('./tv_harness');

const AMY = { id: 1, name: 'amy', avatar: null };
const BOB = { id: 2, name: 'bob', avatar: null };
const CY = { id: 3, name: 'cy', avatar: null };

// Two people paired, amy watching; `t.meDown` answers `me` with a busy 429 while it is set.
function peopleApp(who = [AMY, BOB]) {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.who = who;
  t.meDown = false;
  t.mes = 0;
  const view = { id: 1, name: 'amy' };
  t.answers.poll = () => ready({ people: t.who.map((p) => p.name), avatars: {}, viewer: view, play: null });
  t.answers['app/home'] = { rows: [] };
  t.answers.me = () => {
    t.mes += 1;
    if (t.meDown) return [429, { ok: false, error: 'rate_limited' }];
    return { ok: true, id: 1, name: 'Living room', people: t.who, viewer: view, capabilities: {} };
  };
  t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false, hdr_surround: true };
  t.top = () => t.win.TV.screen.top();
  // The picker drawn last: the one Home replaced may still be fading out.
  t.who$ = () => { const all = t.appDoc.querySelectorAll('.tvp-who'); return all[all.length - 1]; };
  t.picks = () => t.who$().querySelectorAll('.tvp-pick').map((n) => n.textContent);
  t.listed = () => t.appDoc.querySelectorAll('.tvs-person-n').map((n) => n.textContent);
  t.switches = () => t.appDoc.querySelectorAll('.tvs-switch');
  t.run();
  return t;
}

// The cold open asks who is watching; amy is picked, and Home is up.
async function onHome(t) {
  await t.step(50);
  t.key(OK);
  await t.step(500);
}

const SCENARIOS = {
  // The first read of the switches fails: it is asked again quietly, and the switches settle.
  async settingsReadRetries() {
    const t = peopleApp();
    let tries = 0;
    t.answers.settings = () => ((tries += 1) < 3 ? [502, { ok: false, error: 'unreachable' }] : { ok: true, auto_skip: true, reduce_loud: false, hdr_surround: true });
    await onHome(t);
    t.win.TV.screen.push('settings');
    await t.step(50);
    const first = { posts: t.paths('settings').length, waiting: t.switches().map((n) => n.classList.contains('is-wait')) };
    await t.step(9000);
    return {
      first, posts: t.paths('settings').length, checked: t.switches().map((n) => n.getAttribute('aria-checked')),
      waiting: t.switches().map((n) => n.classList.contains('is-wait')),
      said: t.appDoc.querySelector('.tvs').textContent, toast: t.appDoc.getElementById('tvx-toast').textContent,
    };
  },
  // Two presses whose answers come back the other way round: the same switch twice (`same`), or one
  // switch and then another. What each switch shows once both are in.
  async settingsCrossed(which) {
    const t = peopleApp();
    const server = { ok: true, auto_skip: true, reduce_loud: false, hdr_surround: true };
    let slow = false;
    // Each change is made at once; the first press's answer is the slow one. `failed`: the first
    // press is not saved, and its answer, a failure, comes after a later press on the other switch.
    t.answers.settings = (call) => {
      if (slow && which === 'failed') return [502, { ok: false, error: 'unreachable' }, null, 500];
      Object.assign(server, call.body);
      return [200, { ...server }, null, slow ? 500 : 20];
    };
    await onHome(t);
    t.win.TV.screen.push('settings');
    await t.step(100);
    const [skip, loud] = t.switches();
    slow = true;
    skip.click();
    slow = false;
    (which === 'same' ? skip : loud).click();
    await t.step(1000);
    return {
      server: { auto_skip: server.auto_skip, reduce_loud: server.reduce_loud },
      shown: { auto_skip: skip.getAttribute('aria-checked') === 'true', reduce_loud: loud.getAttribute('aria-checked') === 'true' },
      toast: t.appDoc.getElementById('tvx-toast').textContent,
    };
  },
  // The read fails every time: after its tries the switches say so, and a press asks once more.
  async settingsReadFails() {
    const t = peopleApp();
    let up = false;
    t.answers.settings = () => (up ? { ok: true, auto_skip: true, reduce_loud: false, hdr_surround: true } : [502, { ok: false, error: 'unreachable' }]);
    await onHome(t);
    t.win.TV.screen.push('settings');
    await t.step(9000);
    const [skip] = t.switches();
    const failed = { posts: t.paths('settings').length, said: t.appDoc.querySelector('.tvs').textContent };
    await t.step(20000);
    const stops = t.paths('settings').length;
    up = true;
    t.win.TV.focus.to(skip);
    skip.click();
    await t.step(100);
    return {
      failed, stops, posts: t.paths('settings').length, checked: t.switches().map((n) => n.getAttribute('aria-checked')),
      waiting: t.switches().map((n) => n.classList.contains('is-wait')), said: t.appDoc.querySelector('.tvs').textContent,
    };
  },
  // The people are known, then `me` fails as Settings opens: the list stays.
  async settingsKeepsPeople() {
    const t = peopleApp();
    await onHome(t);
    t.win.TV.screen.push('settings');
    await t.step(50);
    const before = t.listed();
    t.key(BACK);
    await t.step(400);
    t.meDown = true;
    t.win.TV.screen.push('settings');
    await t.step(50);
    return { before, top: t.top(), after: t.listed(), swap: t.appDoc.querySelector('.tvs-btn').getAttribute('hidden') };
  },
  // Who's watching, opened from Settings while `me` fails: the faces and the focus stay, and no
  // word of it; `me` is asked again, and a later answer draws the list.
  async whoKeepsFaces() {
    const t = peopleApp();
    await onHome(t);
    t.win.TV.screen.push('settings');
    await t.step(50);
    t.meDown = true;
    t.win.TV.screen.push('who', {});
    await t.step(50);
    const first = { top: t.top(), picks: t.picks(), focused: t.win.TV.focus.current().textContent };
    t.win.TV.focus.to(t.who$().querySelectorAll('.tvp-pick')[1]);
    const asked = t.mes;
    await t.step(3100);
    const later = { picks: t.picks(), focused: t.win.TV.focus.current().textContent, retried: t.mes > asked, said: t.who$().textContent };
    t.meDown = false;
    t.who = [AMY, BOB, CY];
    await t.step(3100);
    return { first, later, healed: t.picks(), focused: t.win.TV.focus.current().textContent };
  },
  // Nothing known and `me` failing: the picker says the server is not answering, and tries again.
  async nothingKnown() {
    const t = peopleApp();
    t.meDown = true;
    await t.step(50);
    const said = t.who$().textContent;
    const asked = t.mes;
    t.meDown = false;
    await t.step(3100);
    return { top: t.top(), said, retried: t.mes > asked, picks: t.picks() };
  },
};

SCENARIOS[process.argv[2]](process.argv[3]).then((out) => process.stdout.write(JSON.stringify(out)), (e) => { console.error(e); process.exit(1); });
