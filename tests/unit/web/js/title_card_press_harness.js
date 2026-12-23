// What a press on an admin's card does once it is answered, undone or refused, and where the focus
// goes when the card was drawn anew meanwhile. It borrows the page of title_manage_harness.js.
// Usage: node title_card_press_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, 'title_manage_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\]\(\)[\s\S]*$/, 'module.exports = { load, film, show, showFacts, filmToCome, DEL };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, film, show, showFacts, filmToCome, DEL } = mod.exports;

const scenarios = {
  async filmDeletedWithThePassword() {
    const p = film();
    p.replies[DEL('501')] = [[403, { ok: false, error: 'reauth_required', reauth_required: true }], [200, { ok: true, message: 'Gone' }]];
    await p.press(p.row('delete'));
    await p.answer(true);
    p.password().querySelector('input').value = 'made-up';
    const before = p.page.refreshed;
    await p.press(p.password().querySelectorAll('button')[1]);
    return { before, refreshed: p.page.refreshed, sent: p.writes().filter((c) => c[0] === DEL('501')).length, toasts: p.toasts() };
  },

  async keepLookingNotStopped() {
    const p = load('ttl_lost', filmToCome());
    let refuse;
    p.win.MM.later = () => new Promise((resolve, reject) => { refuse = reject; });
    await p.press(p.row('fetch'));
    const off = p.row('fetch').getAttribute('aria-checked');
    refuse(new p.win.MM.api.APIError('refused', 'The download engine is starting.', 503, null, { message: 'The download engine is starting.' }));
    await p.wait(400);
    return { off, after: p.row('fetch').getAttribute('aria-checked'), toasts: p.toasts(), refreshed: p.page.refreshed };
  },

  async qualityUndone() {
    const p = show();
    const answer = (id) => { const f = showFacts(); f.engine.profile_id = id; f.engine.profiles.push({ id: 3, name: '4K', upgrades: false }); return [200, f]; };
    p.page.f.engine.profiles.push({ id: 3, name: '4K', upgrades: false });
    const was = p.page.f.engine.profile_id;
    p.replies['POST /api/watch/manage/show-1234/profile'] = [answer(3), answer(was)];
    const before = p.row('quality').textContent;
    await p.press(p.row('quality'));
    await p.press(p.row('pick-3', p.sheet()));
    const set = p.row('quality').textContent;
    await p.press(p.doc.querySelector('.ui-toast__action'));
    return { before, set, after: p.row('quality').textContent };
  },

  async openerDrawnAnew() {
    const p = film();
    const opener = p.row('delete');
    await p.press(opener);
    p.page.f.engine.refused = 2;
    p.page.changed();
    await p.answer(false);
    return { replaced: p.row('delete') !== opener, onIt: p.doc.activeElement === p.row('delete'), sent: p.writes() };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)), (e) => { console.error(e.stack || e); process.exitCode = 1; });
