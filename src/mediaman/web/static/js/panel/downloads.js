/* The panel's Downloads page: what is waited for, drawn by downloads/panel.js, and a title's other
 * copies, each a place of the panel. What stands under the row (the indexers, NZBGet and the
 * folders) is filled by the scripts of those pages, into [data-dl-settings].
 *
 * Needs core/dom.js, watch/you.js, downloading.js and downloads/{say,list,panel,copies}.js; for an
 * admin with downloads on, panel/disks.js too.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var D = MM.downloads;
  var el = MM.dom.el;
  var COPIES = /^downloads\/copies\/(.+)$/;
  var NAMES = { movie: 'Films', tv: 'TV', anime: 'Anime' };

  var root = document.querySelector('[data-you-group="downloads"]');
  var box = root.querySelector('[data-dl-list]');
  var copiesBox = root.querySelector('[data-dl-copies]');
  var admin = document.getElementById('you').hasAttribute('data-admin');

  var wanted = null; // the key whose copies the view on show asks for
  var drawn = null; // and the key whose copies it has
  var read = false; // whether the disks have been asked for

  /* Where a title waits for room: how full the disk it goes to is, and the way to Disk space. */
  function room(row) {
    var disks = MM.panel && MM.panel.disks;
    if (!disks) return null;
    if (!read) {
      read = true;
      disks.read();
    }
    var kind = row.kind === 'show' ? 'tv' : 'movie';
    var disk = disks.list().filter(function (one) { return disks.kinds(one).indexOf(kind) >= 0; })[0];
    var words = el('span', 'dl-disk__go', ['Make room in Disk space', MM.dom.icon('i-chevron-right')]);
    var inside = [];
    if (disk && disk.readable !== false) {
      inside.push(el('span', 'dl-disk__line', [
        el('b', '', disks.kinds(disk).map(function (one) { return NAMES[one]; }).join(' and ')),
        el('span', '', disks.size(disk.available_bytes) + ' available of ' + disks.size(disk.total_bytes))
      ]), disks.bar(disk));
    }
    return el('a', 'dl-disk', inside.concat(words), { href: '/?you=storage', 'data-you-go': 'storage' });
  }

  function options() {
    var copies = !!copiesBox;
    var off = !!root.querySelector('.dl-off');
    return { admin: admin, copies: copies, off: off, room: admin ? room : null, drawn: openCopies, title: wanted };
  }

  function shut() {
    wanted = drawn = null;
    if (D.copies) D.copies.close();
  }

  /* A title's copies, once what is waited for is known. */
  function openCopies() {
    if (!wanted || wanted === drawn || !D.panel.loaded()) return;
    var row = D.panel.row(wanted);
    drawn = wanted;
    if (!row || !row.copies) {
      D.copies.close();
      copiesBox.textContent = '';
      copiesBox.appendChild(el('div', 'dl-none', [
        el('h3', '', 'No copies to choose'),
        el('p', '', 'This title isn’t waited for any more.'),
        el('a', 'gl-btn', 'Back to Downloads', { href: '/?you=downloads', 'data-you-go': 'downloads' })
      ]));
      return;
    }
    var key = wanted;
    var missing = (row.eps || []).filter(function (e) { return e.state === 'missing'; });
    D.copies.open(Object.assign({}, row, { episode: missing.length === 1 ? missing[0].n : undefined }), {
      box: copiesBox,
      back: function () { MM.you.up(); },
      chosen: function () { D.panel.chosen(key); }
    });
  }

  document.addEventListener('mm:you-shown', function (e) {
    if (e.detail.group !== 'downloads') return;
    var copies = copiesBox && COPIES.exec(e.detail.path);
    var key = copies ? copies[1] : null;
    if (key !== wanted) shut();
    wanted = key;
    if (e.detail.again) {
      read = false;
      MM.downloading.now();
    }
    D.panel.show(box, options());
  });

  document.addEventListener('mm:you-hidden', function (e) {
    if (e.detail.group !== 'downloads') return;
    var closed = !document.documentElement.classList.contains('has-you');
    if (closed) read = false;
    shut();
    D.panel.hide(closed);
  });

  document.addEventListener('mm:disks-read', function () { D.panel.redraw(); });

  MM.you.remember('downloads', { read: D.panel.keep, put: D.panel.put });
})();
