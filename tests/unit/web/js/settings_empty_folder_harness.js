// Drives the folder of one library on Quality & Files (js/settings/files/folders.js) where the
// server asks about an empty folder, and prints what it saw as JSON.
'use strict';
const { load } = require('./setup_dom');

const unwritable = process.argv[2] === 'unwritable';
const root = { unmarked: unwritable, warning: 'Plex still lists 3 titles in this folder.', id: 4, kind: 'movie', path: '/media/films', exists: true, asks: true, free_bytes: null,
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
    foldHtml: (html, open) => '<div class="setg-fold' + (open ? '' : ' is-shut') + '"><div class="setg-fold-inner">' + html + '</div></div>',
    fold: (el, open) => el.classList.toggle('is-shut', !open),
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
  page.doc.body.appendChild(block.ask);
  page.doc.body.appendChild(block.el);
  const fold = () => block.ask.querySelector('.setg-fold').classList.contains('is-shut');
  const asked = block.ask.textContent;
  const before = { shut: fold(), inTheBlock: block.el.textContent.includes('Is its disk connected?') };
  page.click(page.doc, block.ask.querySelector('[data-yes]'));
  await page.settle();
  process.stdout.write(JSON.stringify({ asked, before, calls: page.calls, shut: fold(), left: block.ask.textContent,
    told: page.win.told, focused: page.doc.activeElement === block.ask }));
})();
