/* The parts of templates/_passkey.html that do something. Needs core/dom.js.
 *
 *   MM.codes.boxes(root, {onFull})  root is the .pk-code; onFull(digits) runs once the sixth is in.
 *                                   Returns {bad(), busy(on), off(on), clear()}
 *   MM.codes.show(root, codes, {username})
 *                                   writes the recovery codes into root and wires Copy and Download
 */
(function () {
  'use strict';
  window.MM = window.MM || {};

  var SAID_MS = 1600;

  function boxes(root, opts) {
    var input = root.querySelector('input');
    var cells = [].slice.call(root.querySelectorAll('i'));
    var sent = '';

    function paint() {
      cells.forEach(function (cell, n) {
        cell.textContent = input.value.charAt(n);
        cell.classList.toggle('at', n === input.value.length && !input.readOnly && !input.disabled);
      });
    }

    function unmark() {
      root.classList.remove('is-bad');
      input.removeAttribute('aria-invalid');
    }

    function take(text) {
      if (input.readOnly || input.disabled) return;
      var digits = text.replace(/\D/g, '').slice(0, 6);
      input.value = digits;
      if (digits) unmark();
      paint();
      if (digits.length < 6) sent = '';
      else if (digits !== sent) {
        sent = digits;
        opts.onFull(digits);
      }
    }

    input.addEventListener('input', function () { take(input.value); });
    // Before maxlength cuts a pasted "123 456" short.
    input.addEventListener('paste', function (e) {
      if (!e.clipboardData) return;
      e.preventDefault();
      take(e.clipboardData.getData('text'));
    });
    paint();

    function clear() {
      input.value = sent = '';
      unmark();
      paint();
    }

    return {
      clear: clear,
      busy: function (on) {
        input.readOnly = on;
        paint();
      },
      off: function (on) {
        if (on) {
          input.readOnly = false;
          clear();
        }
        input.disabled = on;
        root.classList.toggle('is-off', on);
        paint();
      },
      bad: function () {
        input.readOnly = false;
        clear();
        root.classList.add('is-bad');
        input.setAttribute('aria-invalid', 'true');
        input.focus();
      }
    };
  }

  // The button says what it did for a moment, at the width it had.
  function said(button, word) {
    clearTimeout(button.mmSaid);
    if (!button.mmWord) {
      button.mmWord = button.textContent;
      button.style.minWidth = button.offsetWidth + 'px';
    }
    button.textContent = word;
    button.mmSaid = setTimeout(function () {
      button.textContent = button.mmWord;
      button.mmWord = '';
      button.style.minWidth = '';
    }, SAID_MS);
  }

  function show(root, codes, opts) {
    var list = root.querySelector('.pk-codes');
    list.textContent = '';
    codes.forEach(function (code) {
      var item = document.createElement('li');
      item.textContent = code;
      list.appendChild(item);
    });
    var copy = root.querySelector('[data-codes-copy]');
    var save = root.querySelector('[data-codes-save]');
    // Set, not added, so that a new set of codes takes the old one's place.
    copy.onclick = function () {
      window.MM.dom.copyText(codes.join('\n')).then(
        function () { said(copy, 'Copied'); },
        function () { if (window.UIFeedback) window.UIFeedback.error('Couldn’t copy. Use Download instead.'); });
    };
    save.onclick = function () {
      var first = 'mediaman recovery codes for ' + opts.username + '. Each works once.';
      var url = window.URL.createObjectURL(new window.Blob([[first].concat(codes).join('\n') + '\n'], { type: 'text/plain' }));
      var link = document.createElement('a');
      link.href = url;
      link.download = 'mediaman-recovery-codes.txt';
      document.body.appendChild(link);
      link.click();
      link.remove();
      // Safari reads the file after the press has been handled.
      setTimeout(function () { window.URL.revokeObjectURL(url); }, SAID_MS);
      said(save, 'Saved');
    };
  }

  window.MM.codes = { boxes: boxes, show: show };
})();
