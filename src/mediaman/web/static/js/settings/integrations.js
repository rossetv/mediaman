/**
 * settings/integrations.js — Integrations settings module.
 *
 * Responsibilities:
 *   - Each service's answer: its row's dot (and the overview's tile), and why a check failed
 *   - The section list's Email, AI and Connections lines, each telling of its own services: it
 *     keeps its own words until something is wrong, and changes them once every check has answered
 *   - The names and the NZBGet dot of Connections' links to the services set up elsewhere
 *   - A Save beside the Test of an open card that holds edits
 *   - Manual test buttons (<button data-test-service="…">), which test what their card holds
 *   - How each service last answered, sent with the page (#ov-status), and a test, one after
 *     another, of those whose answer is old, failed, or of settings a save has changed
 *   - Plex library sync button (#btn-sync-library), with the server's reason on failure
 *   - The line in AI's first card (#setg-ai-need): a key to save, the one the provider in use refused,
 *     or the monthly limit
 *   - The badge on each of those lines, counting its services whose check failed
 *   - The Email card's provider cards, and its fields and mark for the provider chosen in them
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.dom  (core/dom.js)
 *   MM.reauth.run (core/reauth.js)
 *   MM.settings.savebar.isEdited (settings/savebar.js)
 *   MM.settings.overview.paintService (settings/overview.js)
 *   MM.settings.ai (settings/ai.js) — the AI card, told how its provider answers
 *   MM.settings.providers (settings/providers.js) — the Email card's provider cards
 *   window.UIFeedback (toasts)
 *
 * Tells: mm:service-answered on document, with detail {service, answer}, as a test of the saved
 * settings ends
 *
 * Exposes:
 *   MM.settings.integrations.init()
 *   MM.settings.integrations.setConnStatus(service, tone, label, typed, days) — `days`: how old
 *     the answer is, said once it is a day
 *   MM.settings.integrations.kept() — how each service last answered as the page was made, by its test
 *   MM.settings.integrations.answered(service, answer) — what another read of the service showed
 *   MM.settings.integrations.summary() — the services with a problem, as { text, checking, problems }
 *   MM.settings.integrations.paintListCount()
 *   MM.settings.integrations.paintTests()   — called by savebar.js
 *   MM.settings.integrations.recheck(keys, values) — called by savebar.js: the settings just stored
 *   MM.settings.integrations.mailFields(valueOf) — what the chosen mail provider needs to send
 *   MM.settings.integrations.mailKeys — every setting of every mail provider
 *   MM.settings.integrations.mailOwn(valueOf) — every setting of the chosen mail provider, its choice too
 *   MM.settings.integrations.showMailProvider() — called by savebar.js after it puts values back
 *   MM.settings.integrations.chooseMailProvider(provider, focus) — a provider's card was chosen
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  /* What each mail provider needs to send. Never chosen, the provider is Mailgun. */
  var MAIL_FIELDS = {
    mailgun: ['mailgun_domain', 'mailgun_api_key', 'mailgun_from_address'],
    ses: ['ses_region', 'ses_access_key_id', 'ses_secret_access_key', 'ses_from_address'],
    smtp: ['smtp_host', 'smtp_from_address'],
  };
  /* All a provider has to be set, what it needs to send and what it may have besides. */
  var MAIL_OWN = {
    mailgun: MAIL_FIELDS.mailgun,
    ses: MAIL_FIELDS.ses,
    smtp: MAIL_FIELDS.smtp.concat(['smtp_port', 'smtp_security', 'smtp_username', 'smtp_password']),
  };
  var MAIL_KEYS = ['mail_provider'].concat(MAIL_OWN.mailgun, MAIL_OWN.ses, MAIL_OWN.smtp);

  /* The provider whose fields the card shows now; null before the page is first drawn. */
  var shownMail = null;
  /* By provider, the last answer of a check of its saved values and of its typed ones, each with the
     values of its own fields it checked. */
  var mailAnswers = {};
  /* The provider whose typed values the header's answer is of; null when it is of the saved ones. */
  var mailPillTyped = null;
  /* The provider shown when the Email card's Test was last pressed: its answer is that one's. */
  var mailTested = null;
  /* Whether that is not the provider saved. */
  var otherMail = false;
  /* Extra room under the list that keeps it from scrolling back, and what it was before. */
  var held = null;

  /* Another provider changes what is above and below its cards. Scrolled back to where they stood, they stay
     under the pointer; at the end of the list that needs room, kept until the person scrolls up from it. */
  function keepSelect(scroller, to) {
    var slack = to - (scroller.scrollHeight - scroller.clientHeight);
    if (slack > 0) {
      var fresh = !held || held.scroller !== scroller;
      var pad = parseFloat(window.getComputedStyle(scroller).paddingBottom) || 0;
      if (fresh) held = { scroller: scroller, base: scroller.style.paddingBottom, basePx: pad, at: to };
      scroller.style.paddingBottom = (pad + slack) + 'px';
      if (fresh) {
        var mine = held;
        // The page's own scroll to `at` and the settling of the swap's height are no leaving of it; the room
        // goes only as far as the person scrolls up from it, so the cards keep pace with the wheel.
        scroller.addEventListener('scroll', function release() {
          if (held !== mine) { scroller.removeEventListener('scroll', release); return; }
          var up = mine.at - scroller.scrollTop;
          if (up < 1) return;
          var left = (parseFloat(scroller.style.paddingBottom) || 0) - up;
          mine.at = scroller.scrollTop;
          if (left > mine.basePx) { scroller.style.paddingBottom = left + 'px'; return; }
          scroller.removeEventListener('scroll', release);
          scroller.style.paddingBottom = mine.base;
          held = null;
        }, { passive: true });
      }
    }
    if (held && held.scroller === scroller) held.at = to;
    scroller.scrollTop = to;
  }

  function easeMailSwap(swap, was, scroller, anchor, from) {
    var now = swap.offsetHeight;
    if (scroller) {
      var off = anchor.getBoundingClientRect().top - from;
      if (off) keepSelect(scroller, scroller.scrollTop + off);
    }
    if (!was || was === now || !swap.animate || MM.dom.reducedMotion()) return;
    var tokens = window.getComputedStyle(document.documentElement);
    swap.animate(
      [{ height: was + 'px', overflowY: 'clip' }, { height: now + 'px', overflowY: 'clip' }],
      { duration: parseFloat(tokens.getPropertyValue('--dur-slow')) * 1000, easing: tokens.getPropertyValue('--ease-out').trim() }
    );
  }

  function mailProvider(valueOf) {
    var chosen = valueOf('mail_provider');
    return MAIL_FIELDS.hasOwnProperty(chosen) ? chosen : 'mailgun';
  }

  /* What the Email check needs: Mailgun's is checked without its from address, as it always was. */
  function mailCheckOf(provider) {
    return provider === 'mailgun' ? ['mailgun_domain', 'mailgun_api_key'] : MAIL_FIELDS[provider];
  }
  function mailCheckFields(valueOf) { return mailCheckOf(mailProvider(valueOf)); }

  /* A field's saved value. Before the save bar has read the page, the page holds what is saved. */
  function savedField(id) {
    var sb = MM.settings.savebar;
    var kept = sb && sb.savedValue ? sb.savedValue(id) : undefined;
    return kept === undefined ? fieldValue(id) : kept;
  }

  function mailValues(p, valueOf) { return JSON.stringify(MAIL_OWN[p].map(valueOf)); }

  /* How a provider's last check answered, while its fields still hold what it checked; '' else. */
  function mailAnswerOf(p) {
    var now = mailValues(p, fieldValue);
    var held = ['typed', 'saved'].map(function (k) { return (mailAnswers[p] || {})[k]; })
      .filter(function (a) { return a && a.values === now; })[0];
    return held ? held.tone : '';
  }

  /* What an SMTP server refuses is a login; any other provider, a key. */
  function refusedWord(tone, p) { return tone === 'refused' && p === 'smtp' ? 'Login refused' : SHORT[tone]; }

  /* The mail provider saved; until the save bar knows, `chosen`. */
  function savedMail(chosen) {
    var sb = MM.settings.savebar;
    var kept = sb && sb.savedValue ? sb.savedValue('mail_provider') : undefined;
    return MAIL_FIELDS.hasOwnProperty(kept) ? kept : kept === undefined ? chosen : 'mailgun';
  }

  /* A mail provider's card: how its last check answered, else whether it is the one in use or has
     what it needs to send saved. */
  function mailState(p, saved) {
    var tone = mailAnswerOf(p);
    if (tone === 'ok') return { text: 'Connected' };
    if (tone === 'err' || tone === 'refused') return { text: refusedWord(tone, p), cls: 'is-err' };
    var setUp = mailCheckOf(p).every(savedField);
    if (!setUp) return { text: 'Not set up', cls: 'is-off' };
    return p === saved ? { text: 'In use' } : { text: 'Not in use', cls: 'is-off' };
  }

  function drawMailCards(chosen, saved) {
    var group = document.querySelector('#intg-email .ai2-provs');
    if (group) MM.settings.providers.draw(group, chosen, function (p) { return mailState(p, saved); });
  }

  /* The AI provider the settings choose: its key is the AI's to check. */
  function aiProvider(valueOf) { return valueOf('ai_provider') === 'anthropic' ? 'anthropic' : 'openai'; }
  function aiName(p) { return p === 'anthropic' ? 'Claude' : 'OpenAI'; }

  /* `fields` are what a service must have to be checked (or a function of the settings that
     returns them), `also` what else its check reads, and `test` the check to ask for, where it is
     not the service's own. One mediaman can do without is `optional`: left unset it reads as not
     set up, quietly, and is never counted as a problem. */
  var AUTO_CHECKS = [
    { service: 'tmdb',    name: 'TMDB',   fields: ['tmdb_read_token'], optional: true },
    { service: 'omdb',    name: 'OMDb',   fields: ['omdb_api_key'], optional: true },
    { service: 'ai',      name: 'AI',     fields: function (valueOf) { return [aiProvider(valueOf) + '_api_key']; }, also: ['ai_provider'], test: aiProvider, optional: true },
    { service: 'email',   name: 'Email',  fields: mailCheckFields, also: MAIL_KEYS },
    // Last, as Overview reads Plex by itself (setup/overview.js), and then it is not tested.
    { service: 'plex',    name: 'Plex',   fields: ['plex_url', 'plex_token'] },
  ];

  function isOptional(service) {
    return AUTO_CHECKS.some(function (c) { return c.optional && c.service === service; });
  }

  /* How each service last answered, by service: its tone, its word, and whether that is of typed values. */
  var standing = {};

  /* The sections of the list that speak of services, each of its own. */
  var LINES = { email: ['email'], ai: ['ai'], connections: ['plex', 'tmdb', 'omdb'] };
  var NAMES = { email: 'Email', ai: 'AI', connections: 'Connections' };

  /* What the section list says of services with a problem, once every check has answered (of the
     services *among*, or of all): the
     problem first, by name when it is the only one ("TMDB not answering · 5 of 6 connected"), and
     '' with none, or with nothing set up at all. A needed service left unset is a problem; an
     optional one is only not set up. */
  function summary(among) {
    var checks = among ? AUTO_CHECKS.filter(function (c) { return among.indexOf(c.service) !== -1; }) : AUTO_CHECKS;
    var total = checks.length;
    var ok = 0, spare = 0, unset = 0, problems = [];
    var checking = checks.some(function (c) {
      var s = standing[c.service];
      if (!s || s.tone === 'untested') return true;
      if (s.tone === 'ok') ok += 1;
      else if (s.tone === 'off') unset += 1;
      if (s.tone === 'off' && c.optional) spare += 1;
      else if (s.tone !== 'ok') problems.push({ name: c.name, word: s.word });
      return false;
    });
    if (checking) return { text: '', checking: true, problems: 0 };
    // With nothing at all set up, nothing is a problem yet.
    var none = AUTO_CHECKS.every(function (c) { return (standing[c.service] || {}).tone === 'off'; });
    if (!problems.length || none) return { text: '', problems: 0 };
    // The one service of its section is already named by it.
    if (total === 1) return { text: problems[0].word, problems: 1 };
    var counts = spare ? ok + ' connected · ' + spare + ' not set up' : ok + ' of ' + total + ' connected';
    var problem = problems.length === 1 ? problems[0].name + ' ' + problems[0].word.toLowerCase()
      : problems.length + ' services need attention';
    // A narrow line breaks only between its parts, never inside "3 not set up", and a dot stays
    // with the part after it, never left at the end of a line.
    var text = [problem, counts].join(' · ').split(' · ').map(function (part) {
      return part.replace(/ /g, '\u00a0');
    }).join(' \u00b7\u00a0');
    return { text: text, problems: problems.length };
  }

  /* How a service stands, in a word, on its pill; an open card says a longer answer above its fields.
     `refused` is a service that answered but turned the key, token or login away: drawn as `err`, marked apart. */
  var SHORT = { ok: 'Connected', err: 'Not answering', refused: 'Key refused', warn: 'Rate limited', off: 'Not set up' };

  function isProblem(tone) { return tone === 'err' || tone === 'refused' || tone === 'warn' || tone === 'off'; }

  /* The failures of the services *among*: those not answering and those that refused the key. */
  function failures(among) {
    var out = { down: 0, refused: 0 };
    among.forEach(function (service) {
      var tone = (standing[service] || {}).tone;
      if (tone === 'err') out.down += 1;
      else if (tone === 'refused') out.refused += 1;
    });
    return out;
  }

  /* "1 service is not answering", "2 keys refused", or "1 not answering, 2 keys refused". */
  function failureWords(f) {
    var keys = f.refused + (f.refused === 1 ? ' key refused' : ' keys refused');
    if (f.down && f.refused) return f.down + ' not answering, ' + keys;
    if (f.refused) return keys;
    return f.down + (f.down === 1 ? ' service is' : ' services are') + ' not answering';
  }

  /* The line at the top of a card's fields that says why a check failed; hidden while there is no more to say. */
  function drawWhy(service, tone, label, short) {
    var card = document.getElementById('intg-' + service);
    var body = card && card.querySelector('.intg-card-bd');
    // AI says why under the key it is about.
    if (!body || service === 'ai') return;
    var why = body.querySelector('.intg-why');
    var say = (tone === 'err' || tone === 'refused' || tone === 'warn') && label !== short;
    if (!why) {
      if (!say) return;
      why = document.createElement('p');
      why.className = 'intg-why';
      (body.querySelector('.setg-fold-inner') || body).prepend(why);
    }
    why.classList.toggle('is-warn', tone === 'warn');
    why.textContent = say ? label : '';
    why.hidden = !say;
  }

  /* The Save beside a card's Test, for a card holding edits: the save bar's own Save, where the eye is. */
  function drawSave(btn, edited) {
    var save = btn.parentNode && btn.parentNode.querySelector('.intg-save');
    if (!save) {
      if (!edited) return;
      save = document.createElement('button');
      save.type = 'button';
      save.className = 'btn btn--primary intg-save';
      save.textContent = 'Save';
      // The bar's own Save would take a click made here for a key press, and bring the phone's keyboard back.
      save.addEventListener('click', function (e) { MM.settings.savebar.save(e.detail === 0); });
      btn.parentNode.insertBefore(save, btn);
    }
    // Saved, the button goes; the focus it held moves on to Test.
    if (!edited && document.activeElement === save) btn.focus({ preventScroll: true });
    save.hidden = !edited;
  }

  /* The newest check of each service: an older one answers for settings since replaced. */
  var newest = {};
  function begin(service) {
    newest[service] = (newest[service] || 0) + 1;
    return newest[service];
  }
  function isNewest(service, run) { return newest[service] === run; }
  /* The run of each service's pressed Test while it is unanswered. */
  var pressed = {};

  function serviceName(btn) {
    // The Email card is headed by the saved provider, which may not be the one tested.
    if (btn.getAttribute('data-test-service') === 'email') return 'Email';
    var h = btn.closest('.intg-card') && btn.closest('.intg-card').querySelector('h3');
    return h ? h.textContent.trim() : btn.getAttribute('data-test-service');
  }

  function fieldValue(id) {
    var el = document.getElementById(id);
    return el ? el.value : '';
  }

  // A throttled service is not a disconnected one, so a 429 gets the
  // warning tone, which the list's badge does not count. One that answered and
  // turned the credentials away is told apart from one not answering. Returns the label.
  function setFailedStatus(service, err, typed, days) {
    var limited = !!err && err.status === 429;
    var refused = !!err && typeof err.error === 'string' && /^auth_failed\b/.test(err.error);
    // An answer that was kept is no error of a request: it holds its own words.
    var label = limited ? 'Rate limited' : MM.api.messageOf(err, (err && err.ok === false && err.message) || 'Connection failed');
    MM.settings.integrations.setConnStatus(service, limited ? 'warn' : refused ? 'refused' : 'err', label, typed, days);
    return label;
  }

  function needs(check, valueOf) {
    return typeof check.fields === 'function' ? check.fields(valueOf) : check.fields;
  }

  /* What a check of `service` reads, as its card holds it now; the shown mail provider's alone. */
  function typedValues(service) {
    var check = AUTO_CHECKS.filter(function (c) { return c.service === service; })[0];
    if (!check) return {};
    var keys = service === 'email'
      ? MM.settings.integrations.mailOwn(fieldValue)
      : needs(check, fieldValue).concat(check.also || []);
    var out = {};
    keys.forEach(function (id) {
      if (!document.getElementById(id)) return;
      var value = fieldValue(id);
      // Spaces alone are no value; the server keeps a saved secret for an empty one.
      out[id] = value.trim() ? value : '';
    });
    return out;
  }

  function isSet(c, valueOf) { return needs(c, valueOf).every(valueOf); }
  function testOf(c, valueOf) { return c.test ? c.test(valueOf) : c.service; }

  /* How a service answered, from a test or as it was kept. */
  function paintAnswer(service, answer) {
    if (answer.ok) MM.settings.integrations.setConnStatus(service, 'ok', 'Connected', false, answer.days);
    else setFailedStatus(service, answer, false, answer.days);
  }

  function tell(service, answer) {
    document.dispatchEvent(new CustomEvent('mm:service-answered', { detail: { service: service, answer: answer } }));
  }

  /* The checks not set up say so; those that are, are returned. */
  function setUp(checks, valueOf) {
    return checks.filter(function (c) {
      if (isSet(c, valueOf)) return true;
      begin(c.service);
      MM.settings.integrations.setConnStatus(c.service, 'off', 'Not set up');
      return false;
    });
  }

  /* Tests *checks* one after another; what each showed before stays on show meanwhile. */
  function ask(checks, valueOf) {
    var queue = checks.map(function (c) {
      return { service: c.service, test: testOf(c, valueOf), run: begin(c.service) };
    });
    function next() {
      var q = queue.shift();
      if (!q) { look(); return; }
      if (!isNewest(q.service, q.run)) { next(); return; }
      function heard(answer) {
        // mediaman itself not answering, or turning its own test down, says nothing new of the service.
        var silent = (answer.error === 'network_error' || answer.status === 429) && standing[q.service].tone !== 'untested';
        // One that reached the service or was turned down counts towards asking less often.
        if (!answer.ok && answer.error !== 'network_error' && isNewest(q.service, q.run)) putBack(q.service);
        if (isNewest(q.service, q.run) && !silent) {
          paintAnswer(q.service, answer);
          tell(q.service, answer);
        }
        next();
      }
      MM.api.post('/api/settings/test/' + encodeURIComponent(q.test) + '?auto=1')
        .then(function () { heard({ ok: true }); }, heard);
    }
    if (!queue.length) { look(); return; }
    // After what else runs now: a newer check of the same service takes this one's place.
    setTimeout(MM.api.poll(next), 0);
  }

  function autoTest(checks, valueOf) {
    var set = setUp(checks, valueOf);
    set.forEach(function (c) { MM.settings.integrations.setConnStatus(c.service, 'untested', 'Testing…'); });
    ask(set, valueOf);
  }

  /* ── When a service is tested again ── */

  /* While Settings is looked at, a service that failed is tested again, so that its fault goes by
     itself once it is mended: after a minute, then less often while it goes on failing, as each test
     counts towards the day's limit. The others are tested each hour. */
  var WAIT_MINUTES = [1, 2, 5, 10];
  var MINUTE_MS = 60000;
  var HOUR_MS = 3600000;
  var again = null, lookedAt = 0, allAt = 0;

  /* By service, its failures in a row and the time before which it is not tested again. */
  var missed = {};

  function putBack(service) {
    var times = (missed[service] || {}).times || 0;
    missed[service] = { times: times + 1, until: Date.now() + WAIT_MINUTES[Math.min(times, WAIT_MINUTES.length - 1)] * MINUTE_MS };
  }

  function until(c) { return (missed[c.service] || {}).until || 0; }

  function hasFailed(c) {
    var tone = (standing[c.service] || {}).tone;
    return tone === 'err' || tone === 'refused' || tone === 'warn';
  }

  function look() {
    clearTimeout(again);
    if (document.hidden || (MM.you && !MM.you.shown('settings'))) return;
    var now = Date.now(), all = now - allAt >= HOUR_MS;
    var failed = AUTO_CHECKS.filter(hasFailed);
    if (!all && !failed.length) return;
    var wait = Math.max(lookedAt + MINUTE_MS, all ? 0 : Math.min.apply(null, failed.map(until))) - now;
    if (wait > 0) { again = setTimeout(look, wait); return; }
    lookedAt = now;
    if (all) allAt = now;
    ask(AUTO_CHECKS.filter(function (c) {
      var s = standing[c.service] || {};
      // One being tested, or that tells of typed values, is the person's own.
      return isSet(c, savedField) && !s.typed && s.tone !== 'untested' && (all || (hasFailed(c) && until(c) <= now));
    }), savedField);
  }

  /* The page opens with how each service last answered, and tests those due: one that failed
     last, as it may take long to fail again. */
  function start() {
    var kept = MM.settings.integrations.kept();
    function keptOf(c) { return kept[testOf(c, fieldValue)]; }
    var set = setUp(AUTO_CHECKS, fieldValue);
    set.forEach(function (c) {
      if (keptOf(c)) paintAnswer(c.service, keptOf(c));
      else MM.settings.integrations.setConnStatus(c.service, 'untested', 'Testing…');
    });
    lookedAt = allAt = Date.now();
    ask(set.filter(function (c) { return !keptOf(c) || keptOf(c).due; })
      .sort(function (a, b) { return hasFailed(a) - hasFailed(b); }), fieldValue);
    document.addEventListener('mm:you-shown', look);
    document.addEventListener('visibilitychange', look);
  }

  /* ── What AI lacks, in its first card ── */
  var aiRefused = false;
  var ai = { hasKey: false, provider: 'openai' };
  /* How full the month's AI budget is: 'near', 'over' or ''. */
  var aiBudget = '';
  var aiResumes = '';

  /* The provider in use and whether its key is stored, as the settings are stored. */
  function readAiSettings(valueOf) {
    ai.provider = aiProvider(valueOf);
    ai.hasKey = !!valueOf(ai.provider + '_api_key');
  }

  function aiLine() { return document.getElementById('setg-ai-need'); }

  /* What the switch, as it now stands, lacks from the provider in use: the key it refused, or a stored key. */
  function drawAiNeed() {
    var line = aiLine();
    if (!line) return;
    var sw = document.querySelector('[data-target="suggestions_enabled"]');
    var on = !sw || sw.getAttribute('aria-checked') === 'true';
    var need = aiRefused ? 'refused' : on && !ai.hasKey ? 'key' : aiBudget ? 'budget' : '';
    var name = aiName(ai.provider);
    var said = need + ':' + name + ':' + aiBudget;
    if (line.getAttribute('data-said') === said || (!need && !line.getAttribute('data-need'))) return;
    line.setAttribute('data-need', need);
    line.setAttribute('data-said', said);
    line.classList.toggle('is-open', !!need);
    if (!need) return; // The words stay while the line shuts.
    var text = line.querySelector('p');
    var link = document.createElement('a');
    link.href = need === 'budget' ? '#ai-spending' : '#intg-ai';
    link.textContent = need === 'key' ? name + ' key' : need === 'budget' ? 'Spending' : 'Provider';
    text.textContent = '';
    if (need === 'budget') {
      text.append(aiBudget === 'over'
        ? 'This month’s AI spending has reached its limit; new AI work is paused until ' + aiResumes + '. See '
        : 'This month’s AI spending is near its limit. See ', link, '.');
      return;
    }
    text.append(need === 'refused' ? name + ' refused the key. Check it under ' : 'Needs ' + (ai.provider === 'openai' ? 'an ' : 'a '), link, '.');
  }

  function startAiNeed() {
    var line = aiLine();
    if (!line) return;
    aiRefused = line.getAttribute('data-need') === 'refused';
    aiBudget = line.getAttribute('data-budget') || '';
    aiResumes = line.getAttribute('data-resumes') || 'next month';
    readAiSettings(fieldValue);
    // On the document, so the switch has flipped by the time the line is drawn.
    ['click', 'keydown'].forEach(function (type) {
      document.addEventListener(type, function (e) {
        if (MM.you && !MM.you.shown('settings')) return;
        if (e.target && e.target.closest && e.target.closest('[data-target="suggestions_enabled"]')) drawAiNeed();
      });
    });
  }

  /* The names of the mail service and the AI provider in use, where the list and Connections say
     them, as the settings are stored. */
  function nameUsed(valueOf) {
    var mail = { ses: 'Amazon SES', smtp: 'SMTP' }[mailProvider(valueOf)] || 'Mailgun';
    var line = document.querySelector('.stx-link[data-sec="email"] .stx-link__sub');
    if (line) {
      var idle = 'Weekly email, ' + mail;
      // Over a problem's words the new name waits for the problem to pass.
      var at = line.getAttribute('data-idle');
      if (at === null || line.textContent === at) line.textContent = idle;
      line.setAttribute('data-idle', idle);
    }
    var names = { email: mail, ai: aiName(aiProvider(valueOf)) };
    Object.keys(names).forEach(function (service) {
      var el = document.querySelector('[data-used-name="' + service + '"]');
      if (el) el.textContent = names[service];
    });
  }

  /* NZBGet and the indexers are set up and checked in Downloading: their dot says what it read. */
  function paintGrabber() {
    var row = document.querySelector('[data-used-dot="nzbget"]');
    var D = MM.settings.downloading;
    var data = D && (D.data || D.known);
    if (!row || !data) return;
    var levels = (data.problems || []).filter(function (p) {
      return p.about === 'nzbget' || p.about === 'indexer';
    }).map(function (p) { return p.level; });
    var tone = levels.indexOf('setup') !== -1 ? ['off', 'Not set up']
      : levels.indexOf('stop') !== -1 ? ['err', 'Not answering']
      : levels.indexOf('warn') !== -1 ? ['warn', 'Needs a look']
      : data.checking ? ['untested', 'Testing…'] : ['ok', 'Connected'];
    row.classList.remove('ok', 'warn', 'err', 'off', 'untested');
    row.classList.add(tone[0]);
    row.setAttribute('title', tone[1]);
    var dot = row.querySelector('.conn-dot');
    dot.setAttribute('role', 'img');
    dot.setAttribute('aria-label', tone[1]);
  }

  /* AI's list line says how full the month's budget is, unless a problem of its provider stands there. */
  function paintBudgetLine(line) {
    var card = aiLine();
    var words = { near: 'Near its monthly limit', over: 'Monthly limit reached' }[card && card.getAttribute('data-budget')];
    var idle = line.getAttribute('data-idle');
    var bad = line.classList.contains('is-bad');
    if (!bad && idle !== null) line.textContent = words || idle;
    line.classList.toggle('is-warn', !!words && !bad);
  }

  /* A list line speaks up only for a problem, and only once every check of its
     own has answered, so that its words do not change under the reader, or change once. */
  function paintListLine(item, said) {
    var line = item.querySelector('.stx-link__sub');
    if (!line) return;
    if (line.getAttribute('data-idle') === null) line.setAttribute('data-idle', line.textContent);
    if (said.checking) return;
    line.textContent = said.problems ? said.text : line.getAttribute('data-idle');
    line.classList.toggle('is-bad', said.problems > 0);
    if (item.getAttribute('data-sec') === 'ai') paintBudgetLine(line);
  }

  // Before the AI card redraws, which reads it from the line.
  function readAiBudget(values) {
    var line = aiLine();
    if (!line || values.ai_monthly_budget === undefined) return;
    var cap = Number(values.ai_monthly_budget) || 0;
    var spent = Number(line.getAttribute('data-spent')) || 0;
    // The server's thresholds: it warns from 80% of the limit.
    aiBudget = !cap || spent / cap < 0.8 ? '' : spent >= cap ? 'over' : 'near';
    line.setAttribute('data-budget', aiBudget);
    var listed = document.querySelector('.stx-link[data-sec="ai"] .stx-link__sub');
    if (listed) paintBudgetLine(listed);
  }

  MM.settings.integrations = {

    /* A row's answer is a dot named by its word; the word is shown beside it only for a problem,
       or quietly for an optional service left unset. */
    summary: summary,

    setConnStatus: function (service, tone, label, typed, days) {
      // A check of what the card holds answers for the provider shown at the press; any other, for the one saved.
      var mailOf = null;
      if (service === 'email' && tone !== 'untested') {
        mailOf = typed ? mailTested || shownMail : savedMail(mailProvider(fieldValue));
        mailAnswers[mailOf] = mailAnswers[mailOf] || {};
        mailAnswers[mailOf][typed ? 'typed' : 'saved'] = { tone: tone, values: mailValues(mailOf, typed ? fieldValue : savedField) };
        mailPillTyped = typed ? mailOf : null;
      }
      var short = (mailOf && refusedWord(tone, mailOf)) || SHORT[tone] || label;
      var word = days ? short + ' ' + days + (days === 1 ? ' day ago' : ' days ago') : short;
      var optional = isOptional(service);
      standing[service] = { tone: tone, word: word, typed: !!typed };
      if (tone === 'ok') delete missed[service];
      document.querySelectorAll('[data-conn="' + service + '"]').forEach(function (el) {
        el.classList.remove('ok', 'warn', 'err', 'off', 'untested', 'is-refused');
        if (tone === 'refused') el.classList.add('err', 'is-refused');
        else el.classList.add(tone);
        el.classList.toggle('is-spare', tone === 'off' && optional);
        el.setAttribute('title', word);
        var dot = el.querySelector('.conn-dot');
        if (dot) {
          dot.setAttribute('role', 'img');
          dot.setAttribute('aria-label', word);
        }
        el.querySelectorAll('[data-conn-label]').forEach(function (span) {
          span.textContent = word;
          span.hidden = !isProblem(tone);
          span.setAttribute('aria-hidden', 'true');
        });
      });
      drawWhy(service, tone, label, short);
      if (MM.settings.overview) MM.settings.overview.paintService(service, tone, word);
      MM.settings.integrations.paintListCount();
      if (service === 'ai' && MM.settings.ai) MM.settings.ai.conn(tone, label);
      if (mailOf && shownMail !== null) drawMailCards(shownMail, savedMail(mailProvider(fieldValue)));
      // Found refused while the page is open: told as the served page tells it.
      if (service === 'ai' && tone === 'refused' && !typed) {
        aiRefused = true;
        drawAiNeed();
      }
      // The provider took the saved key, which the server has forgotten refusing.
      if (service === 'ai' && tone === 'ok' && aiRefused && !typed) {
        aiRefused = false;
        drawAiNeed();
      }
    },

    kept: function () {
      var box = document.getElementById('ov-status');
      return JSON.parse((box && box.getAttribute('data-answers')) || '{}');
    },

    answered: function (service, answer) {
      // What the person asked to be tested stands: the test still running, or its answer for typed values.
      if ((standing[service] || {}).typed || (pressed[service] && isNewest(service, pressed[service]))) return;
      begin(service);
      paintAnswer(service, answer);
    },

    paintListCount: function () {
      Object.keys(LINES).forEach(function (sec) {
        var item = document.querySelector('.stx-link[data-sec="' + sec + '"]');
        if (!item) return;
        var f = failures(LINES[sec]);
        var failed = f.down + f.refused;
        var said = summary(LINES[sec]);
        paintListLine(item, said);
        var badge = item.querySelector('.stx-badge');
        if (!failed) {
          if (badge) badge.remove();
          item.removeAttribute('aria-label');
          return;
        }
        if (!badge) {
          badge = document.createElement('span');
          badge.className = 'stx-badge';
          item.insertBefore(badge, item.querySelector('.stx-link__chev'));
        }
        badge.textContent = String(failed);
        var sub = item.querySelector('.stx-link__sub');
        // Until every check has answered the line says nothing of them, so the count of failures does.
        item.setAttribute('aria-label', NAMES[sec] + ', ' + (sub && !said.checking ? sub.textContent : failureWords(f)));
      });
    },

    /* Whether the card of a Test holds values not saved: its test sends them, and a Save stands beside it. */
    hasEdits: function (btn) {
      var card = btn.closest('.intg-card');
      return !!(card && MM.settings.savebar) &&
        Array.prototype.some.call(card.querySelectorAll('input[id], select[id]'), MM.settings.savebar.isEdited);
    },

    paintTests: function () {
      document.querySelectorAll('[data-test-service]').forEach(function (btn) {
        if (btn.disabled) return;
        var edited = MM.settings.integrations.hasEdits(btn);
        // Leaving a field for this button repaints it mid-press, and Safari drops the click if the text is replaced.
        if (btn.textContent !== 'Test') btn.textContent = 'Test';
        btn.setAttribute('aria-label', 'Test ' + serviceName(btn));
        if (btn.closest('.intg-acts')) drawSave(btn, edited);
      });
    },

    /* The pill label changes on the page-load auto-check too, so only this
       separate region is announced, and only for a pressed Test. */
    announce: function (service, text) {
      document.querySelectorAll('#intg-' + service + ' > [data-conn-announce]').forEach(function (el) {
        el.textContent = text;
      });
    },

    /* Checks each service that reads one of `keys`. `values` are the settings as now stored:
       a field may hold a newer edit. */
    recheck: function (keys, values) {
      readAiBudget(values);
      if (MM.settings.ai) MM.settings.ai.saved(keys);
      readAiSettings(function (id) { return values[id]; });
      if (keys.indexOf(ai.provider + '_api_key') !== -1 || keys.indexOf('ai_provider') !== -1) aiRefused = false;
      drawAiNeed();
      function valueOf(id) { return values[id]; }
      if (keys.indexOf('mail_provider') !== -1 || keys.indexOf('ai_provider') !== -1) nameUsed(valueOf);
      autoTest(AUTO_CHECKS.filter(function (c) {
        var reads = needs(c, valueOf).concat(c.also || []);
        // An answer of typed values that were put back speaks of nothing the card now holds.
        var putBack = (standing[c.service] || {}).typed &&
          reads.every(function (id) { return fieldValue(id) === savedField(id); });
        return putBack || reads.some(function (key) { return keys.indexOf(key) !== -1; });
      }), valueOf);
    },

    mailFields: function (valueOf) { return MAIL_FIELDS[mailProvider(valueOf)]; },
    mailKeys: MAIL_KEYS,
    mailOwn: function (valueOf) { return ['mail_provider'].concat(MAIL_OWN[mailProvider(valueOf)]); },

    /* Shows the Email card's fields for the provider its cards choose. The card's mark follows the
       choice; the overview's is the saved provider's, as is the status it sits beside. */
    showMailProvider: function () {
      var choice = document.getElementById('mail_provider');
      if (!choice) return;
      var anchor = document.querySelector('#intg-email .ai2-provs') || choice;
      var provider = mailProvider(fieldValue);
      var sb = MM.settings.savebar;
      var saved = savedMail(provider);
      var card = choice.closest('.intg-card');
      // Nothing saved to send with has no answer to hide: the pill goes on saying "Not set up".
      var setUp = !sb || !sb.savedValue || mailCheckOf(saved).every(function (id) { return sb.savedValue(id); });
      var swap = document.querySelector('.mail-swap');
      var moves = !!swap && shownMail !== null && shownMail !== provider;
      var scroller = moves && card ? card.closest('.stx__body') : null;
      var was = moves ? swap.offsetHeight : 0;
      var from = scroller ? anchor.getBoundingClientRect().top : 0;
      document.querySelectorAll('[data-shown-by="mail_provider"]').forEach(function (row) {
        if (!row.closest('.mail-set')) row.hidden = row.getAttribute('data-shown-for') !== provider;
      });
      document.querySelectorAll('.mail-set').forEach(function (set) {
        var on = set.getAttribute('data-shown-for') === provider;
        set.hidden = !on;
        // A set shut mid-entrance never finishes it.
        set.classList.remove('is-entering');
        if (on && moves && MM.settings.rows) MM.settings.rows.enter(set);
      });
      var port = document.getElementById('smtp_port');
      if (port) port.setAttribute('placeholder', fieldValue('smtp_security') === 'tls' ? '465' : '587');
      otherMail = provider !== saved;
      if (card) card.classList.toggle('is-other-provider', otherMail && setUp);
      if (moves) easeMailSwap(swap, was, scroller, anchor, from);
      shownMail = provider;
      MM.settings.integrations.settleMailAnswer();
      document.querySelectorAll('[data-mark-of="email"]').forEach(function (tile) {
        var mark = (tile.closest('.intg-card') ? provider : saved) === 'mailgun' ? 'mailgun' : 'email';
        tile.className = tile.className.replace(/\bgy-[\w-]+/, 'gy-' + mark);
        var use = tile.querySelector('use');
        if (use) use.setAttribute('href', '#logo-' + mark);
      });
    },

    /* Each provider's rows stand in a set of their own, to show and fold as one. */
    stackMailProviders: function () {
      var rows = document.querySelectorAll('[data-shown-by="mail_provider"]');
      if (!rows.length || rows[0].closest('.mail-set')) return;
      var swap = document.createElement('div');
      swap.className = 'mail-swap';
      rows[0].parentNode.insertBefore(swap, rows[0]);
      Object.keys(MAIL_FIELDS).forEach(function (provider) {
        var set = document.createElement('div');
        set.className = 'mail-set';
        set.hidden = true;
        set.setAttribute('data-shown-for', provider);
        swap.appendChild(set);
        rows.forEach(function (row) {
          if (row.getAttribute('data-shown-for') !== provider) return;
          row.hidden = false;
          row.removeAttribute('hidden');
          set.appendChild(row);
        });
      });
    },

    /* The person chose another provider: what was typed for the one left stays in its fields, out of
       what is saved, until that provider is shown again. */
    changeMailProvider: function () {
      var sb = MM.settings.savebar;
      MM.settings.integrations.showMailProvider();
      if (sb) sb.markDirty();
    },

    /* A mail field was edited or put back: an answer of other values than the fields hold is no longer
       told, and the header's, of typed values gone, is asked of the saved settings again. */
    settleMailAnswer: function () {
      if (shownMail !== null) drawMailCards(shownMail, savedMail(mailProvider(fieldValue)));
      if (!mailPillTyped || mailAnswers[mailPillTyped].typed.values === mailValues(mailPillTyped, fieldValue)) return;
      mailPillTyped = null;
      autoTest(AUTO_CHECKS.filter(function (c) { return c.service === 'email'; }), savedField);
    },

    /* The person chose a provider's card: as a field typed in, its choice is an edit. */
    chooseMailProvider: function (provider, focus) {
      var input = document.getElementById('mail_provider');
      if (!input || input.value === provider) return;
      input.value = provider;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      if (focus) document.querySelector('#intg-email .ai2-prov[data-prov="' + provider + '"]').focus();
    },

    /* A field a save was refused for sits in a provider not shown: that provider is chosen, as if by
       the person. */
    showField: function (field) {
      if (MM.settings.ai) MM.settings.ai.showField(field);
      var set = field && field.closest && field.closest('.mail-set');
      var choice = document.getElementById('mail_provider');
      if (!set || !choice || !set.hidden) return;
      choice.value = set.getAttribute('data-shown-for');
      MM.settings.integrations.changeMailProvider();
    },

    init: function () {
      var self = MM.settings.integrations;

      // An answer that already holds the service's name as a whole word is not given it twice.
      function said(btn, label) {
        var name = serviceName(btn);
        if (!name) return label;
        var word = /\w/;
        for (var at = label.indexOf(name); at !== -1; at = label.indexOf(name, at + 1)) {
          var before = at === 0 ? '' : label.charAt(at - 1);
          var after = label.charAt(at + name.length);
          if (!word.test(before) && !word.test(after)) return label;
        }
        return name + ': ' + label;
      }

      // Back as it was before a test whose password was not given: the saved settings' answer.
      function untested(service, btn) {
        btn.disabled = false;
        self.paintTests();
        var sb = MM.settings.savebar;
        var savedOf = sb && sb.savedValue ? function (id) { return sb.savedValue(id); } : fieldValue;
        autoTest(AUTO_CHECKS.filter(function (c) { return c.service === service; }), savedOf);
      }

      function testService(service, btn) {
        var run = pressed[service] = begin(service);
        // Values the card holds and the server has not are tested in place of the saved ones.
        var typed = !!btn && self.hasEdits(btn);
        if (service === 'email') mailTested = shownMail;
        var card = btn && btn.closest('.intg-card');
        self.setConnStatus(service, 'untested', 'Testing…', typed);
        if (btn) self.announce(service, '');
        if (btn) {
          // While it works the button is named by what it shows; the result is read out by the card.
          btn.disabled = true; btn.textContent = 'Testing…'; btn.removeAttribute('aria-label');
        }
        var url = '/api/settings/test/' + encodeURIComponent(service);
        // A saved secret sent to an address typed in its place asks who you are, as saving it would.
        (typed ? MM.reauth.run(function () { return MM.api.post(url, typedValues(service)); },
          { what: 'test ' + serviceName(btn) + ' with what you typed' }) : MM.api.post(url))
          .then(function (res) {
            if (!isNewest(service, run)) return;
            pressed[service] = 0;
            self.setConnStatus(service, 'ok', 'Connected', typed);
            if (!typed) tell(service, { ok: true });
            if (btn) { btn.textContent = 'OK ✓'; self.announce(service, serviceName(btn) + ': Connected'); }
            // A pass that proves less than it seems says what is still unchecked.
            if (btn && res && res.message) window.UIFeedback.toast(res.message, { duration: 8000 });
          })
          .catch(function (err) {
            if (!isNewest(service, run)) return;
            pressed[service] = 0;
            if (err && err.error === 'reauth_cancelled') { untested(service, btn); btn = null; return; }
            // MM.api rejects on ok:false too, so a failed test lands here.
            var label = setFailedStatus(service, err, typed);
            if (!typed) { tell(service, err); look(); }
            // A throttled test did not fail; the button says to try again later.
            if (btn) { btn.textContent = (err && err.status === 429) ? 'Try later' : 'Failed'; self.announce(service, said(btn, label)); }
            // Over another mail provider's fields the card's own line is hidden: its answer is told here.
            if (btn && card && card.classList.contains('is-other-provider') && err && err.status !== 429) {
              window.UIFeedback.toast(said(btn, label), { duration: 8000 });
            }
          })
          .then(function () {
            // .then used as finally (broad browser compat).
            if (!btn) return;
            setTimeout(function () {
              var keepFocus = MM.dom.focusStillIn(btn);
              btn.disabled = false;
              self.paintTests();
              if (keepFocus) btn.focus({ preventScroll: true });
            }, 1600);
          });
      }

      document.querySelectorAll('[data-test-service]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          testService(btn.getAttribute('data-test-service'), btn);
        });
      });

      var mailChoice = document.getElementById('mail_provider');
      if (mailChoice) mailChoice.addEventListener('input', self.changeMailProvider);
      MAIL_KEYS.forEach(function (id) {
        var el = id !== 'mail_provider' && document.getElementById(id);
        if (el) el.addEventListener(el.tagName === 'SELECT' ? 'change' : 'input', self.settleMailAnswer);
      });
      var mailCards = document.querySelector('#intg-email .ai2-provs');
      if (mailCards) MM.settings.providers.bind(mailCards, self.chooseMailProvider);
      var mailSecurity = document.getElementById('smtp_security');
      if (mailSecurity) mailSecurity.addEventListener('change', self.showMailProvider);
      self.stackMailProviders();
      self.showMailProvider();

      if (MM.settings.ai) MM.settings.ai.init();
      start();
      startAiNeed();
      document.addEventListener('mm:downloading-read', paintGrabber);
      paintGrabber();

      // The errors are libraries left out, by name or gone from Plex, and single items.
      function whatFailed(res) {
        var names = res.unread || [], gone = res.gone || 0;
        var rest = res.errors - names.length - gone, said = [];
        if (names.length) {
          var one = names.length === 1;
          var list = one ? names[0] : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
          said.push('Couldn’t sync ' + list + (one ? ', so it stays as it was.' : ', so they stay as they were.'));
        }
        if (rest > 0) {
          said.push(rest.toLocaleString('en-GB') + (rest === 1 ? ' item failed and stays as it was.' : ' items failed and stay as they were.'));
        }
        if (said.length) said.push('Press Sync now again.');
        if (gone) {
          said.push('Plex no longer lists ' + gone + ' of the libraries you ticked. If you made ' +
            (gone === 1 ? 'it again in Plex, tick the new one' : 'them again in Plex, tick the new ones') +
            ' under Libraries.');
        }
        return said.join(' ');
      }

      // A failed sync's words stay until closed, or until Settings is left, where they would lie
      // over Watch's buttons; the next press takes them away.
      var failure = null, unread = null;
      function sayFailed(message, passing) {
        var stays = !passing && window.MM.you.shown('settings');
        // Said elsewhere in the pane, it goes by itself: it is said again, to stay, back in Settings.
        unread = !stays && !passing && document.documentElement.classList.contains('has-you') ? message : null;
        failure = window.UIFeedback.toast(message, stays ? { variant: 'error', close: function () {} } : { variant: 'error' });
        var button = document.getElementById('btn-sync-library');
        var over = failure.getBoundingClientRect(), under = button.getBoundingClientRect();
        if (over.top < under.bottom && over.bottom > under.top && over.left < under.right && over.right > under.left) {
          button.scrollIntoView({ block: 'center' });
        }
      }
      document.addEventListener('mm:you-hidden', function (e) {
        if (failure && e.detail.group === 'settings') window.UIFeedback.dismiss(failure);
        if (!document.documentElement.classList.contains('has-you')) unread = null;
      });
      document.addEventListener('mm:you-shown', function (e) {
        if (!unread || e.detail.group !== 'settings') return;
        window.UIFeedback.dismiss(failure);
        sayFailed(unread);
      });

      var syncBtn = document.getElementById('btn-sync-library');
      if (syncBtn) syncBtn.addEventListener('click', function () {
        var orig = syncBtn.textContent;
        if (failure) window.UIFeedback.dismiss(failure);
        unread = null;
        // Build the in-flight label as a spinner + text node so the spinner
        // animates alongside the label. Avoid innerHTML for safety.
        while (syncBtn.firstChild) syncBtn.removeChild(syncBtn.firstChild);
        var spinner = document.createElement('span');
        spinner.className = 'btn-spinner';
        spinner.setAttribute('aria-hidden', 'true');
        syncBtn.appendChild(spinner);
        syncBtn.appendChild(document.createTextNode('Syncing…'));
        syncBtn.disabled = true;
        MM.api.post('/api/library/sync')
          .then(function (res) {
            var synced = (res && res.synced) || 0, failed = (res && res.errors) || 0;
            var items = synced.toLocaleString('en-GB') + (synced === 1 ? ' item' : ' items');
            if (failed) {
              syncBtn.textContent = failed.toLocaleString('en-GB') + ' failed';
              sayFailed((synced ? 'Synced ' + items : 'Nothing synced') + '. ' + whatFailed(res));
            } else if (!synced) {
              syncBtn.textContent = '0 synced';
              // A person has to act on this, so it stays longer than a passing note.
              window.UIFeedback.toast('Nothing synced. Choose libraries to scan under Libraries, then save.',
                { duration: 8000 });
            } else {
              syncBtn.textContent = 'Synced ✓';
              window.UIFeedback.success('Synced ' + items + ' from Plex.');
            }
          })
          .catch(function (err) {
            syncBtn.textContent = 'Failed';
            // How long to wait is soon untrue.
            sayFailed(MM.api.messageOf(err, 'Library sync failed'), err && err.status === 429);
          })
          .then(function () {
            setTimeout(function () {
              var keepFocus = MM.dom.focusStillIn(syncBtn);
              syncBtn.textContent = orig; syncBtn.disabled = false;
              if (keepFocus) syncBtn.focus({ preventScroll: true });
            }, 1800);
          });
      });
    },
  };

})();
