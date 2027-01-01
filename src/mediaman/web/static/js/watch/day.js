/* When something came or was played, by the person's own calendar. The server words the lead's
 * <time> by its own day; the <mm-day> after it says that again by this one as soon as the page,
 * or a script putting a title in the lead, adds it. Run in the head, so that the server's word is
 * never painted. */
(function () {
  'use strict';

  function midnight(date) { return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime(); }

  var day = window.MMDay = {
    since: function (at) { return Math.max(0, Math.round((midnight(new Date(Date.now())) - midnight(at)) / 86400000)); },
    words: function (days) { return days === 0 ? 'today' : days === 1 ? 'yesterday' : days + ' days ago'; },
  };

  if (!window.customElements) return;
  // An element of its own: the time before it is whole by the time this one is added.
  window.customElements.define('mm-day', class extends HTMLElement {
    connectedCallback() {
      var time = this.previousElementSibling;
      time.textContent = day.words(day.since(new Date(time.getAttribute('datetime'))));
    }
  });
})();
