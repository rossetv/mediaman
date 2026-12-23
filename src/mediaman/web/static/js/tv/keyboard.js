/**
 * The on-screen keyboard Find types with: A to Z, 1 to 0, then Space and Delete.
 *
 * TV.keyboard(parent, press, beyond) draws it into `parent`, a focus row a line, and calls
 * press(what) for each key pressed: a letter or digit, ' ' or 'delete'. `beyond` is each line's,
 * as focus.js has it.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var LINES = ['abcdef', 'ghijkl', 'mnopqr', 'stuvwx', 'yz1234', '567890'];
  var LAST = [
    [' ', 'Space', '<path d="M4 12v7h26v-7"/>'],
    ['delete', 'Delete', '<path d="M11 3h18a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H11L2 13zM16 9l8 8M24 9l-8 8"/>'],
  ];

  function key(row, what, label, press, drawn) {
    var button = document.createElement('button');
    button.setAttribute('type', 'button');
    button.setAttribute('data-f', '');
    button.className = drawn ? 'tv-k is-word' : 'tv-k';
    button.mmPress = what;
    if (drawn) button.innerHTML = '<svg viewBox="0 0 34 26" aria-hidden="true" focusable="false">' + drawn + '</svg>';
    button.appendChild(document.createTextNode(label));
    button.onclick = TV.safe(function () { press(what); });
    row.appendChild(button);
  }

  function line(parent, beyond) {
    var row = document.createElement('div');
    row.className = 'tv-kb-line';
    parent.appendChild(row);
    // Up and down land under the key the focus comes from, as on any keyboard.
    return TV.focus.row(row, { column: true, beyond: beyond });
  }

  TV.keyboard = function (parent, press, beyond) {
    var board = document.createElement('div');
    board.className = 'tv-kb';
    board.setAttribute('role', 'group');
    board.setAttribute('aria-label', 'Keyboard');
    parent.appendChild(board);
    for (var i = 0; i < LINES.length; i++) {
      var row = line(board, beyond);
      for (var j = 0; j < LINES[i].length; j++) key(row, LINES[i].charAt(j), LINES[i].charAt(j).toUpperCase(), press);
    }
    var last = line(board, beyond);
    for (var k = 0; k < LAST.length; k++) key(last, LAST[k][0], LAST[k][1], press, LAST[k][2]);
    return board;
  };
})();
