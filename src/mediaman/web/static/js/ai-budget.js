/* The AI budget's pop-up: an admin is told once, as a toast that stays, when the month's AI spending
 * reaches 80% of its cap, and once more at the cap. _nav.html draws its words in #ai-budget-notice
 * while one is due. Dismissing it, or going to Settings from it, is told to the server, which shows
 * it no more for that level this month. */
(function () {
  'use strict';

  var AT = 'settings/integrations/ai';

  function start() {
    var data = document.getElementById('ai-budget-notice');
    if (!data || !window.UIFeedback) return;
    var notice;
    try { notice = JSON.parse(data.textContent); } catch (e) { return; }
    if (!notice || !notice.line) return;

    // Settings is already open and says it itself: a toast to go there would only cover it. Nothing
    // is told to the server, so the next page, if it is not Settings, still shows it once.
    if (window.MM.you && window.MM.you.shown && window.MM.you.shown('settings')) return;

    var told = null;
    function seen() {
      told = told || window.MM.api.post('/api/settings/ai-budget/dismiss', { level: notice.level })
        .catch(function () { /* shown again on the next page: no harm */ });
      return told;
    }
    function openSettings() {
      // On Watch the pane opens over it; elsewhere Watch opens with the pane.
      if (window.MM.you && window.MM.you.go) {
        seen();
        window.MM.you.go(AT);
        return;
      }
      seen().then(function () { window.location.assign('/?you=' + AT); });
    }
    window.UIFeedback.toast(notice.line, {
      variant: notice.level === 'cap' ? 'error' : 'info',
      action: { label: 'View in Settings', onClick: openSettings },
      close: seen,
    });
  }

  // A moment after the page is drawn: a screen reader hears what comes into the toasts' live
  // region once the page has been read out, and nothing moves while the page arrives.
  function later() { setTimeout(start, 800); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', later);
  else later();
})();
