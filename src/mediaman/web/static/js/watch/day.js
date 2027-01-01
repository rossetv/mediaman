/* When something came or was played, by the person's own calendar. The server words the lead's
 * <time> by its own day; the <mm-day> after it says that again by this one as soon as the page,
 * or a script putting a title in the lead, adds it, again as the page is come back to, and within
 * a minute of the day turning on a page left in view, which mm:day-turned then tells. Run in the
 * head, so that the server's word is never painted. */
(function () {
  'use strict';

  function midnight(date) { return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime(); }

  var day = window.MMDay = {
    since: function (at) { return Math.max(0, Math.round((midnight(new Date(Date.now())) - midnight(at)) / 86400000)); },
    words: function (days) { return days === 0 ? 'today' : days === 1 ? 'yesterday' : days + ' days ago'; },
  };

  if (!window.customElements) return;
  function say(mark) {
    var time = mark.previousElementSibling;
    time.textContent = day.words(day.since(new Date(time.getAttribute('datetime'))));
  }

  // An element of its own: the time before it is whole by the time this one is added.
  window.customElements.define('mm-day', class extends HTMLElement {
    connectedCallback() { say(this); }
  });

  // The day may have turned while the page was left open, or kept to be come back to.
  function again() { document.querySelectorAll('mm-day').forEach(say); }
  document.addEventListener('visibilitychange', again);
  window.addEventListener('pageshow', again);

  // Looked for by the minute: a timer set for midnight would be late after a sleep or a change of
  // the computer's clock or time zone.
  var today = midnight(new Date(Date.now()));
  window.setInterval(function () {
    var now = midnight(new Date(Date.now()));
    if (document.hidden || now === today) return;
    today = now;
    again();
    document.dispatchEvent(new CustomEvent('mm:day-turned'));
  }, 60000);
})();
