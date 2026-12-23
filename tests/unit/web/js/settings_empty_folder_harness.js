// Drives the folder of one library on Quality & Files (js/settings/files/folders.js) where the
// server asks about an empty folder, and prints what it saw as JSON.
'use strict';
const { load } = require('./setup_dom');

const root = { id: 4, kind: 'movie', path: '/media/films', exists: true, asks: true, free_bytes: null,
  total_bytes: null, deletable: 'yes', libraries: ['1'], titles: 0 };

function files(win) {
  const F = {
    data: { roots: [root], found: [] },
    draft: { libraries: [] },
    checks: [],
    library: () => ({ kind: 'movie', root_folder_id: 4 }),
    libs: { rulesKind: (kind) => kind, folder: () => ({ path: root.path, root: F.data.roots[0] }), FULL: 0 },
    esc: (s) => s,
    ico: () => '',
    foldHtml: (html) => '<div class="setg-fold">' + html + '</div>',
    fold() {},
    reload() {
      F.data = { roots: [{ ...root, asks: false }], found: [] };
      return Promise.resolve();
    },
  };
  win.MM.settings = { files: F };
  win.UIFeedback = { error() {}, success: (words) => win.told.push(words) };
  win.told = [];
}

(async () => {
  const page = load([files, 'settings/files/folders.js'], { 'POST /api/engine/roots/4/connected': { ok: true } });
  const block = page.MM.settings.files.folderBlock('1', false);
  page.doc.body.appendChild(block.el);
  const yes = () => block.el.querySelector('[data-yes]');
  const asked = block.el.querySelector('[data-state]').textContent;
  page.click(page.doc, yes());
  await page.settle();
  const at = page.doc.activeElement;
  process.stdout.write(JSON.stringify({ asked, calls: page.calls, stillAsks: !!yes(),
    told: page.win.told, focused: String((at && at.className) || '') }));
})();
