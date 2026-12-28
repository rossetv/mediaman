/**
 * settings/overview.js — Overview's first card and its list of what runs, and Cleanup's rows.
 *
 * Responsibilities:
 *   - Draw the card that says whether anything needs the admin (#ov-now), from what each source
 *     tells it, and say it in the list's Overview line.
 *   - Fill the rows of what runs (#ov-status).
 *   - Have the disks card (settings/disks.js) read on load and after a save, and drawn again as
 *     the eviction switch is turned.
 *   - Keep Cleanup's side line, rows and their words to its switches.
 *
 * Cross-module dependencies:
 *   MM.dom (core/dom.js)
 *   MM.settings.disks (settings/disks.js)
 *   MM.settings.newsletter.standing (settings/newsletter.js)
 *   MM.settings.savebar.savedValue
 *
 * Exposes:
 *   MM.settings.overview.init()
 *   MM.settings.overview.refreshOverviewHero() — after a save or Discard
 *   MM.settings.overview.paintService(service, tone, word) — called by integrations.js
 *   MM.settings.overview.say(source, items, about) — what a source has for the card: items of
 *     { tone: 'warn'|'off'|'checking', title, text, to, bad, acts: [{ label, href|storage|press, primary }] }
 *   MM.settings.overview.answered() — the `about` that setup/overview.js last said
 *   MM.settings.overview.running(name, { sub, tone, setUp, href }) — a row of what runs
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var el = function (tag, cls, content, attrs) { return MM.dom.el(tag, cls, content, attrs); };

  var SOURCES = ['setup', 'answer', 'downloading', 'disks', 'ai', 'services'];
  var told = {}, about = {}, tones = {}, words = {};
  var disksRead = false, drawn = null;

  function card() { return document.getElementById('ov-now'); }
  function data(name) {
    var box = card();
    return (box && box.getAttribute('data-' + name)) || '';
  }

  function saved(id) {
    var sb = MM.settings.savebar;
    var value = sb && sb.savedValue ? sb.savedValue(id) : undefined;
    if (value === undefined) {
      var field = document.getElementById(id);
      value = field ? field.value : undefined;
    }
    return value;
  }

  function aiName() {
    var p = saved('ai_provider');
    if (p === 'anthropic') return 'Claude';
    return p === 'openai' ? 'OpenAI' : data('ai-name') || 'AI';
  }

  function open(words, href, primary) { return { label: words, href: href, primary: primary !== false }; }

  function money(n) { return n < 0.005 ? 'under 1¢' : n < 10 ? '$' + n.toFixed(2) : '$' + Math.round(n); }

  // The month against the limit saved, which may not be the one the page was served with.
  function month() {
    var cap = saved('ai_monthly_budget');
    if (cap === undefined || Number(cap) === Number(data('limit'))) {
      return { budget: data('budget'), short: data('ai-short'), words: data('ai-spent') };
    }
    cap = Number(cap) || 0;
    var need = document.getElementById('setg-ai-need');
    var spent = Number(need && need.getAttribute('data-spent')) || 0;
    var short = cap ? money(spent) + ' of ' + money(cap) : '';
    return {
      // The server's thresholds: it warns from 80% of the limit.
      budget: !cap || spent / cap < 0.8 ? '' : spent >= cap ? 'over' : 'near',
      short: short,
      words: cap ? short + ' this month' : data('ai-spent') && (spent < 0.005 ? '' : 'about ') + money(spent) + ' this month',
    };
  }

  /* ── What each source says ── */

  function disksItems() {
    var D = MM.settings.disks;
    if (!D) return [];
    if (!disksRead) return [{ tone: 'checking', title: 'Reading the disks…' }];
    if (!D.data()) {
      return [{ tone: 'warn', title: 'Couldn’t read the disks', text: 'Nothing is known of their room until they are read.',
        acts: [{ label: 'Try again', press: D.refresh, primary: true }], to: '#setg-overview' }];
    }
    return D.troubles().map(function (t) {
      var settings = open('Cleanup settings', '#setg-cleanup', t.act === 'cleanup');
      var acts = t.act === 'cleanup' ? [settings]
        // Nothing goes from a disk that cannot be read.
        : t.case === 'unread' ? [{ label: 'Try again', press: D.retry, primary: true }, settings]
        : [{ label: 'See what goes next', storage: t.disk, primary: true }, settings];
      return { tone: 'warn', title: t.title, text: t.text, to: '#setg-cleanup', acts: acts, icon: 'i-hard-drive' };
    });
  }

  function aiItems() {
    var name = aiName();
    var refused = tones.ai === 'refused' || data('ai-refused') === 'yes';
    if (refused) {
      return [{ tone: 'warn', bad: true, title: name + ' refused the key', text: 'Nothing is picked or answered until a new one is saved.',
        to: '#intg-ai', acts: [open('Open AI', '#intg-ai')] }];
    }
    var out = [];
    if (tones.ai === 'untested') out.push({ tone: 'checking', title: 'Checking ' + name + '…' });
    if (tones.ai === 'err') {
      out.push({ tone: 'warn', bad: true, title: name + ' isn’t answering', text: 'Nothing is picked or answered until it does.',
        to: '#intg-ai', acts: [open('Open AI', '#intg-ai')] });
    }
    var now = month();
    if (now.budget) {
      var over = now.budget === 'over';
      out.push({ tone: 'warn', title: over ? 'AI has reached its monthly limit' : 'AI is near its monthly limit',
        text: now.short + (over ? '. New AI work is paused until ' + data('resumes') + '.' : '. New AI work pauses when it is reached.'),
        to: '#setg-ai', acts: [open('Open AI', '#setg-ai')] });
    }
    return out;
  }

  var SERVICES = {
    email: { name: 'The mail service', to: '#setg-email', label: 'Open Email', text: 'No mail goes out until it does.' },
    omdb: { name: 'OMDb', to: '#intg-omdb', label: 'Open Connections', text: 'Rotten Tomatoes ratings are missing until it does.' },
  };

  function serviceItems() {
    var out = [];
    Object.keys(SERVICES).forEach(function (service) {
      var s = SERVICES[service], tone = tones[service];
      if (tone === 'untested') {
        out.push({ tone: 'checking', title: 'Checking ' + (service === 'email' ? 'email' : s.name) + '…' });
      } else if (tone === 'err' || tone === 'refused') {
        var login = /^Login/.test(words[service] || '');
        out.push({ tone: 'warn', bad: true, to: s.to, text: s.text, acts: [open(s.label, s.to)],
          title: s.name + (tone === 'err' ? ' isn’t answering' : ' refused the ' + (login ? 'login' : 'key')) });
      }
    });
    return out;
  }

  function plexTrouble() {
    var trouble = data('trouble');
    return trouble ? [{ tone: 'warn', title: 'Nothing is deleted from Plex’s libraries', text: trouble,
      to: '#intg-plex', acts: [open('Open Connections', '#intg-plex')] }] : [];
  }

  function setupItem() {
    return { tone: 'warn', title: 'Nothing is searched for yet', to: '/setup',
      text: 'Setup isn’t finished, so mediaman looks for nothing and deletes nothing by itself. A download you ask for still starts.',
      acts: [open('Finish setup', '/setup')] };
  }

  function allWell() {
    var D = MM.settings.disks, disks = (D && D.data() && D.data().storage) || null;
    var read = disks && disks.configured && (disks.disks || []).every(function (d) { return d.readable !== false; });
    var nearly = read ? disks.disks.filter(D.near)[0] : null;
    if (nearly) {
      return { tone: 'ok', title: 'Ready. Ask for anything.', icon: 'i-hard-drive',
        text: 'The ' + nearly.path + ' disk is almost full. mediaman makes room on it by evicting the ' +
          (nearly.path === 'Films' ? 'films' : 'titles') + ' left untouched longest.',
        acts: [{ label: 'See what goes next', storage: nearly.key }] };
    }
    return { tone: 'ok', title: 'Ready. Ask for anything.', icon: 'i-hard-drive',
      text: read ? 'Every disk has room, and everything you connected answers.' : 'Everything you connected answers.' };
  }

  // Every source's items in order, with what is known to be wrong ahead of what only waits.
  function items() {
    var all = [];
    SOURCES.forEach(function (source) {
      var list = source === 'disks' ? disksItems() : source === 'ai' ? aiItems()
        : source === 'services' ? serviceItems() : told[source] || [];
      if (source === 'answer') {
        if (!told.answer) list = [{ tone: 'checking', title: 'Looking…' }];
        list = list.concat(plexTrouble());
      }
      all = all.concat(list.map(function (item) { return Object.assign({ source: source }, item); }));
    });
    function of(tone) { return all.filter(function (item) { return item.tone === tone; }); }
    return of('warn').concat(of('off'), of('checking'));
  }

  /* ── The card ── */

  var ICONS = { setup: 'i-gear', answer: 'i-plug', downloading: 'i-download', ai: 'i-sparkles', services: 'i-plug', disks: 'i-hard-drive' };
  var LEAD = { warn: ['Needs attention', 'is-care'], ok: ['All well', 'is-ok'] };
  var MARK = { warn: ' is-care', off: ' is-none', checking: ' is-wait', ok: '' };

  function mark(item) {
    var route = el('div', 'dlg-route', null, { 'aria-hidden': 'true' });
    var box = el('span', 'dlg-mk ans-mark' + MARK[item.tone]);
    box.appendChild(MM.dom.icon(item.icon || ICONS[item.source] || 'i-hard-drive'));
    if (item.tone === 'warn') box.appendChild(el('i', '', el('b', '', '!')));
    else if (item.tone === 'ok') box.appendChild(el('i', '', MM.dom.icon('i-check')));
    route.appendChild(box);
    return route;
  }

  function act(spec, key) {
    var look = 'btn btn--' + (spec.primary ? 'primary' : 'ghost');
    var node;
    if (spec.href) {
      node = el('a', look, spec.label, { href: spec.href });
    } else {
      node = el('button', look, spec.label, spec.storage ? { 'data-space-open': 'storage', 'data-space-disk': spec.storage } : null);
      node.type = 'button';
      if (spec.press) node.addEventListener('click', spec.press);
    }
    node.setAttribute('data-k', key);
    return node;
  }

  function also(item) {
    var link = el('a', 'dlg-also__b', null, { href: item.to || '#setg-overview', 'data-k': 'row ' + item.title });
    var dot = item.tone === 'warn' ? (item.bad ? 'err' : 'warn') : item.tone === 'off' ? 'off' : 'untested';
    link.appendChild(el('span', 'conn-dot ' + dot, null, { 'aria-hidden': 'true' }));
    var text = el('span', 'dlg-also__t', item.title);
    if (item.text) text.appendChild(el('small', '', item.text));
    link.appendChild(text);
    link.appendChild(MM.dom.icon('i-chevron-right', 'yo-row__chev'));
    return el('li', '', link);
  }

  function build(first, rest) {
    var now = el('div', 'dlg-now');
    var box = el('div', 'dlg-now__in');
    var top = el('div', 'dlg-now__top');
    var text = el('div', 'dlg-now__txt');
    var lead = LEAD[first.tone];
    if (lead) text.appendChild(el('span', 'dlg-lead ' + lead[1], lead[0]));
    text.appendChild(el('h3', 'dlg-now__t', first.title));
    if (first.text) text.appendChild(el('p', '', first.text));
    if (first.acts && first.acts.length) {
      var acts = el('div', 'dlg-acts');
      first.acts.forEach(function (spec) { acts.appendChild(act(spec, 'act ' + spec.label)); });
      text.appendChild(acts);
    }
    top.appendChild(mark(first));
    top.appendChild(text);
    box.appendChild(top);
    if (rest.length) {
      var list = el('ul', 'dlg-also');
      rest.forEach(function (item) { list.appendChild(also(item)); });
      box.appendChild(list);
    }
    now.appendChild(box);
    return now;
  }

  // The list's Overview line says what the card's title says.
  function paintLine(first) {
    var line = document.querySelector('.stx-link[data-sec="overview"] .stx-link__sub');
    if (!line) return;
    line.textContent = first.tone === 'ok' ? 'All well' : first.title;
    line.classList.toggle('is-warn', first.tone === 'warn' && !first.bad);
    line.classList.toggle('is-bad', first.tone === 'warn' && !!first.bad);
  }

  function render() {
    var box = card();
    if (!box) return;
    var all = items();
    var first = all[0] || allWell();
    var rest = all.slice(1);
    var signature = JSON.stringify([first, rest]);
    paintLine(first);
    var D = MM.settings.disks;
    var toStorage = (first.acts || []).filter(function (a) { return a.storage; })[0];
    if (D && D.lead) D.lead(toStorage && toStorage.storage);
    if (signature === drawn) return; // so what has the focus stays
    drawn = signature;
    var holder = box.querySelector('[data-ov-card]');
    var at = document.activeElement;
    var key = at && holder.contains(at) ? at.getAttribute('data-k') : null;
    holder.replaceChildren(build(first, rest));
    var said = box.querySelector('[role="status"]');
    if (said.textContent !== first.title) said.textContent = first.title;
    if (key === null) return;
    var back = Array.prototype.filter.call(holder.querySelectorAll('[data-k]'), function (n) {
      return n.getAttribute('data-k') === key;
    })[0] || holder.querySelector('[data-k]');
    if (back) back.focus({ preventScroll: true });
  }

  function say(source, list, what) {
    told[source] = list;
    if (what !== undefined) about[source] = what;
    if (source === 'setup') paintCleanupLine();
    render();
  }

  function answered() { return about.answer || {}; }

  /* ── What runs ── */

  function running(name, state) {
    var row = document.querySelector('[data-run="' + name + '"]');
    if (!row) return;
    var sub = row.querySelector('.yo-row__sub');
    if (sub.textContent !== state.sub) sub.textContent = state.sub;
    if (state.href) row.setAttribute('href', state.href);
    var dot = row.querySelector('.conn-dot');
    var button = row.querySelector('.btn-test');
    dot.hidden = !!state.setUp;
    button.hidden = !state.setUp;
    dot.classList.remove('ok', 'warn', 'off');
    dot.classList.add(state.tone || 'off');
    dot.setAttribute('role', 'img');
    dot.setAttribute('aria-label', state.tone === 'ok' ? 'Working' : state.tone === 'warn' ? 'Needs a look' : 'Not checked');
  }

  function answerTone(tone) {
    if (tone === 'ok') return 'ok';
    return tone === 'err' || tone === 'refused' || tone === 'warn' ? 'warn' : 'off';
  }

  function runEmail() {
    var newsletter = MM.settings.newsletter;
    if (!newsletter || !newsletter.standing) return;
    var now = newsletter.standing();
    if (now.lacks) {
      running('email', { sub: now.lacks.to === '#intg-email' ? 'Email is not set up' : 'No web address yet', setUp: true, href: now.lacks.to });
      return;
    }
    var when = !now.day ? 'Not scheduled'
      : (now.date ? now.day.slice(0, 3) + ' ' + now.date : now.day) + ', ' + now.time;
    var people = now.people === null || now.people === undefined ? ''
      : ' · ' + now.people + (now.people === 1 ? ' person' : ' people');
    running('email', { sub: when + people, href: '#setg-email', tone: now.day ? answerTone(tones.email) : 'off' });
  }

  function runAi() {
    var tone = tones.ai;
    if (!tone) return;
    if (tone === 'off') {
      running('ai', { sub: 'AI is not set up', setUp: true });
      return;
    }
    var now = month();
    running('ai', { sub: aiName() + (now.words ? ' · ' + now.words : ''), tone: now.budget ? 'warn' : answerTone(tone) });
  }

  function runOmdb() {
    var tone = tones.omdb;
    if (!tone) return;
    if (tone === 'off') running('omdb', { sub: 'OMDb is not set up', setUp: true });
    else {
      var sub = tone === 'ok' ? 'From OMDb' : tone === 'untested' ? 'Checking OMDb' : 'OMDb: ' + (words.omdb || '').toLowerCase();
      running('omdb', { sub: sub, tone: answerTone(tone) });
    }
  }

  function paintService(service, tone, word) {
    tones[service] = tone;
    words[service] = word;
    // What was said of a refused key ends with that key: it works, it is gone, or another is asked.
    if (service === 'ai' && ['ok', 'off', 'untested'].indexOf(tone) > -1 && card()) card().removeAttribute('data-ai-refused');
    if (service === 'email') runEmail();
    else if (service === 'ai') runAi();
    else if (service === 'omdb') runOmdb();
    render();
  }

  /* ── Cleanup ── */

  // What a switch on the page says, or null with no switch to read.
  function switchOn(target) {
    var tog = document.querySelector('[data-toggle][data-target="' + target + '"]');
    return tog ? tog.getAttribute('aria-checked') === 'true' : null;
  }

  var SIDE_LINES = {
    on: 'Evict only when a disk needs room',
    off: 'Automatic eviction is off',
  };

  // Rows and words that hang on a switch. A number that can't be saved stays on show, to be put right.
  function paintRows() {
    var eviction = switchOn('eviction_mode');
    if (eviction === null) return;
    var limit = switchOn('daily_limit_on') !== false;
    Array.prototype.forEach.call(document.querySelectorAll('[data-row]'), function (row) {
      var key = row.getAttribute('data-row');
      var shown = eviction && (key !== 'daily_limit_gb' || limit);
      var field = document.getElementById(key);
      if (!shown && field && field.type === 'number') {
        var n = Number(field.value);
        shown = field.value === '' || n < Number(field.getAttribute('min')) || n > Number(field.getAttribute('max'));
      }
      row.hidden = !shown;
    });
    ['while', 'unless'].forEach(function (when) {
      Array.prototype.forEach.call(document.querySelectorAll('[data-' + when + ']'), function (node) {
        if (switchOn(node.getAttribute('data-' + when)) === (when === 'while')) node.removeAttribute('data-away');
        else node.setAttribute('data-away', '');
      });
    });
  }

  // Cleanup's line tells the stored amount kept free, never one still being typed.
  function paintCleanupLine() {
    var on = switchOn('eviction_mode');
    var line = document.querySelector('.stx-link[data-sec="cleanup"] .stx-link__sub');
    if (on === null || !line) return;
    var disks = MM.settings.disks;
    var keep = saved('keep_free_gb');
    var held = !!(disks && disks.holding && disks.holding());
    var figures = disks && disks.data && disks.data();
    // Nothing is kept free before setup is finished, or with no library in a folder.
    var idle = (told.setup && told.setup.length > 0) || !!(figures && !figures.storage.configured);
    line.textContent = !on ? SIDE_LINES.off : keep && !held && !idle ? 'Keeps ' + keep + ' GB free on each disk' : SIDE_LINES.on;
  }

  // The side list and the rows say what the switches are set to, as they are turned.
  function paintSideLine() {
    paintCleanupLine();
    paintRows();
    if (MM.settings.disks) MM.settings.disks.repaint();
    render();
  }

  function refreshOverviewHero() {
    if (MM.settings.disks) MM.settings.disks.refresh();
    paintSideLine();
    runAi();
  }

  function init() {
    if (MM.settings.disks) MM.settings.disks.init();
    paintSideLine();
    runEmail();
  }

  document.addEventListener('mm:disks-read', function () {
    disksRead = true;
    paintCleanupLine();
    render();
  });
  document.addEventListener('mm:email-standing', runEmail);
  if (data('waiting')) told.setup = [setupItem()];

  MM.settings.overview = {
    init: init,
    refreshOverviewHero: refreshOverviewHero,
    paintService: paintService,
    paintSideLine: paintSideLine,
    say: say,
    setupItem: setupItem,
    answered: answered,
    running: running,
  };
})();
