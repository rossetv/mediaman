/**
 * The on-screen keyboard Search types with: A to Z, 0 to 9, then Space, Delete and Clear.
 *
 * TV.keyboard(parent, press) draws it into `parent`, a focus row a line, and calls press(what)
 * for each key pressed: a letter or digit, ' ', 'delete' or 'clear'.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var LINES = ['abcdef', 'ghijkl', 'mnopqr', 'stuvwx', 'yz1234', '567890'];
  var LAST = [[' ', 'Space', 'tv-k is-word is-w3'], ['delete', 'Delete', 'tv-k is-word is-w2'], ['clear', 'Clear', 'tv-k is-word']];

  function key(row, what, label, className, press) {
    var button = document.createElement('button');
    button.setAttribute('type', 'button');
    button.setAttribute('data-f', '');
    button.className = className;
    button.textContent = label;
    button.onclick = TV.safe(function () { press(what); });
    row.appendChild(button);
  }

  function line(parent) {
    var row = document.createElement('div');
    row.className = 'tv-kb-line';
    parent.appendChild(row);
    // Up and down land under the key the focus comes from, as on any keyboard.
    return TV.focus.row(row, { column: true });
  }

  TV.keyboard = function (parent, press) {
    var board = document.createElement('div');
    board.className = 'tv-kb';
    board.setAttribute('role', 'group');
    board.setAttribute('aria-label', 'Keyboard');
    parent.appendChild(board);
    for (var i = 0; i < LINES.length; i++) {
      var row = line(board);
      for (var j = 0; j < LINES[i].length; j++) key(row, LINES[i].charAt(j), LINES[i].charAt(j).toUpperCase(), 'tv-k', press);
    }
    var last = line(board);
    for (var k = 0; k < LAST.length; k++) key(last, LAST[k][0], LAST[k][1], LAST[k][2], press);
    return board;
  };
})();
