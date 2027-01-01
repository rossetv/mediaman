/* A disk's own page: its name, stopping the use of it and what follows from where it stands. The
   disk is the one in the address, read with the figures of Disk space.

   Needs core/api.js, core/dom.js, core/reauth.js, panel/parts.js, panel/disks.js, panel/disk.js
   and panel/disk_add.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var root = D.querySelector('[data-you-group="disk"] [data-dk="disk"]');
  if (!root) return;

  var LIVE_MS = 2000; // between readings while its titles move
  var IDLE_MS = 15000;
  var DAY = 86400000;
  var NAMED = 3; // titles named in a sentence before "and N more"
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
    'October', 'November', 'December'];
  var KIND_WORDS = { movie: 'films', tv: 'TV', anime: 'anime' };

  var id = null; // the disk on show
  var read = false; // a reading of the disks came since it was shown
  var failed = false;
  var timer = null;
  var mark = '';
  var typed = null; // the name as typed, while it differs
  var refused = ''; // why the last press failed

  function size(n) { return MM.panel.disks.size(n).replace(/ /g, '\u00a0'); }
  function joined(names) { return MM.panel.disks.joined(names); }
  function listed() { return MM.panel.disks.pool() && MM.panel.disks.listed(id); }

  // "20:46", "yesterday at 20:46", "8 December".
  function since(iso) {
    var d = new Date(iso);
    var now = new Date();
    var clock = ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
    if (d.toDateString() === now.toDateString()) return clock;
    if (d.toDateString() === new Date(now.getTime() - DAY).toDateString()) return 'yesterday at ' + clock;
    return d.getDate() + '\u00a0' + MONTHS[d.getMonth()];
  }

  function reading(d) {
    var data = MM.panel.disks.data();
    return ((data && data.storage && data.storage.disks) || []).filter(function (r) { return r.id === d.id; })[0];
  }

  // The figures of the reading that has them, else what the list alone says.
  function figures(d) {
    var mine = reading(d);
    if (mine && mine.readable !== false) return mine;
    var mayGo = 0;
    var kinds = {};
    Object.keys(d.by_kind || {}).forEach(function (k) {
      mayGo += d.by_kind[k].may_go || 0;
      kinds[k] = { size_bytes: d.by_kind[k].bytes, reclaimable_bytes: d.by_kind[k].may_go };
    });
    return { total_bytes: d.total, free_bytes: d.free, available_bytes: d.free + mayGo, kinds: kinds };
  }

  /* ── Parts ── */

  function lead(title, words, amber) {
    return el('div', 'gl-lead', [el('h3', null, title), words && el('p', amber ? 'gl-amber' : null, words)]);
  }

  function press(label, key, then, main) {
    var b = el('button', 'gl-btn' + (main ? ' gl-btn--main' : ''), label, { type: 'button', 'data-k': key, 'data-changes': '' });
    b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') then(b); });
    return b;
  }

  function row(label, sub, control) {
    return el('div', 'setg-row', [
      el('div', null, [el('div', 'setg-row-lbl', label), sub && el('div', 'setg-row-sub', sub)]),
      el('div', null, control),
    ]);
  }

  // "today at 04:40", "yesterday at 04:12", "on 8 December".
  function at(iso) {
    var said = since(iso);
    return /^\d+:/.test(said) ? 'today at ' + said : /^\d/.test(said) ? 'on ' + said : said;
  }

  // What the disk's speed means for the titles, where there are faster or slower ones beside it.
  function place(d) {
    var tiers = MM.panel.disks.pool().tiers || [];
    var step = tiers.findIndex(function (ids) { return ids.indexOf(d.id) !== -1; });
    if (tiers.length < 2 || step === -1) return '';
    if (!d.speed) return 'Until it is measured, it counts as the slowest.';
    // Not so where a disk kept to its own libraries takes them before this one.
    if (!step) return MM.panel.disks.pool().kept_first ? '' : 'New titles go here first.';
    return 'Titles untouched longest move here from faster disks.';
  }

  function speedRow(d) {
    var sub = [d.speed && d.measured_at && 'Last measured ' + at(d.measured_at) + '.', place(d)].filter(Boolean).join(' ');
    return row('Speed', sub, el('span', 'dk-av', MM.panel.disks.speed(d)));
  }

  // What it keeps free, and why a fast disk keeps more than is set for all.
  function keepsRow(d) {
    var mine = reading(d);
    var keeps = !d.errors && MM.panel.disks.many() && MM.panel.disks.keeps(mine);
    if (!keeps) return null;
    var sub = mine.for_new_bytes
      ? size(mine.keep_free_bytes) + ' as set for all disks, the rest for new titles. Older titles move to slower disks to make room.'
      : 'As set for all disks.';
    return row('Keeps free', sub, el('span', 'dk-av', keeps.charAt(0).toUpperCase() + keeps.slice(1)));
  }

  function group(kids) { return el('div', 'gl-group', kids.filter(Boolean)); }

  function lostBar(label) { return el('span', 'dk-bar is-lost', null, { role: 'img', 'aria-label': label }); }

  function refusedLine() { return refused ? el('p', 'gl-note gl-amber', refused, { role: 'alert' }) : null; }

  /* ── Sending ── */

  function toStorage() {
    MM.panel.diskActions.toSpace();
  }

  var WORDS = {
    name_taken: 'Another disk has that name.',
    bad_name: 'Give the disk a name.',
    last: 'This is the only disk in use.',
    away: 'The disk is away.',
  };

  function send(ask, what, button_, waiting, then) {
    var done = MM.parts.wait(button_, waiting);
    var at = id;
    refused = '';
    MM.reauth.run(ask, { what: what }).then(function () {
      done();
      MM.panel.disks.again();
      if (at === id && then) then();
    }, function (err) {
      done();
      if (err && err.error === 'reauth_cancelled') return;
      MM.panel.disks.again();
      if (at !== id) return;
      var said = err && err.data && err.data.said;
      refused = (err && WORDS[err.error]) || said || MM.api.messageOf(err, 'That did not work. Try again.');
      draw(true);
    });
  }

  function act(path, what, b, waiting) {
    var target = '/api/disks/' + id + path;
    send(function () { return MM.api.post(target); }, what, b, waiting);
  }

  /* ── The name ── */

  function nameRow(d) {
    var value = typed === null ? d.name : typed;
    var input = el('input', 'inp ad-name', null, {
      type: 'text', 'aria-label': 'Name', value: value, maxlength: '64', autocomplete: 'off', spellcheck: 'false',
      'data-k': 'name', 'data-changes': '',
    });
    var save = el('button', 'gl-btn gl-btn--main', 'Save', { type: 'submit', 'data-k': 'save', 'data-changes': '' });
    save.hidden = value === d.name;
    input.addEventListener('input', function () {
      typed = input.value === d.name ? null : input.value;
      save.hidden = typed === null;
    });
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || typed === null) return;
      e.preventDefault();
      e.stopPropagation();
      typed = null;
      input.value = d.name;
      save.hidden = true;
    });
    var form = el('form', 'setg-row dk-name', [
      el('div', null, el('div', 'setg-row-lbl', 'Name')),
      el('div', 'dk-num', [save, input]),
    ], { novalidate: '' });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var name = input.value.trim();
      if (typed === null || save.getAttribute('aria-disabled') === 'true') return;
      if (!name) {
        refused = WORDS.bad_name;
        return draw(true);
      }
      // Only spaces differ: there is nothing to send.
      if (name === d.name) {
        typed = null;
        input.value = d.name;
        save.hidden = true;
        return input.focus();
      }
      var target = '/api/disks/' + id;
      send(function () { return MM.api.put(target, { name: name }); }, 'rename a disk', save, 'Saving…', function () {
        typed = null;
        MM.parts.say('Saved');
      });
    });
    return form;
  }

  /* ── What each state shows ── */

  // With no total known there is no figure to give and no bar to fill.
  function barFor(found) {
    return found.total_bytes ? MM.panel.disks.bar(found) : null;
  }

  function head(d, found) { return withErrors(d, figuresLead(d, found)); }

  // Whatever else holds of the disk, its page says that it gives errors.
  function withErrors(d, top) {
    if (d.errors) top.appendChild(el('p', 'gl-amber', 'Giving errors, so no new titles go there'));
    return top;
  }

  function figuresLead(d, found) {
    if (found.total_bytes) return lead(d.name, size(found.available_bytes) + ' available of ' + size(found.total_bytes));
    var mine = reading(d);
    var failed = !!mine && mine.readable === false;
    return lead(d.name, failed ? 'Can’t be read right now' : '', failed);
  }

  // What stays, a line for each reason.
  function leftLines(d) {
    return d.emptying.left.map(function (why) {
      var all = why.names;
      var shown = all.length > NAMED ? all.slice(0, NAMED).concat((all.length - NAMED) + ' more') : all;
      return el('p', 'gl-note gl-amber', joined(shown) + ' ' + why.said);
    });
  }

  function keepUsing() {
    return press('Keep using it', 'keep', function (b) { act('/keep', 'keep using a disk', b, 'Saving…'); });
  }

  function done() {
    var b = el('button', 'gl-btn gl-btn--main', 'Done', { type: 'button', 'data-k': 'done' });
    b.addEventListener('click', toStorage);
    return b;
  }

  // What stays cannot be moved, so the disk may go; the question that follows frees those titles.
  function restMoved(d) {
    var titles = 0;
    d.emptying.left.forEach(function (why) { titles += why.titles; });
    return [
      withErrors(d, lead('You can unplug ' + d.name + ' now', 'The rest has moved to your other disks. What is named below stays on it.')),
    ].concat(leftLines(d), titles && el('p', 'gl-note',
      'Once it is unplugged, mediaman asks whether it is coming back. “Gone for good” then lets people get ' +
      (titles === 1 ? 'that title' : 'those titles') + ' again.'), refusedLine(), el('div', 'ad-foot', [keepUsing(), done()]));
  }

  function emptying(d) {
    var e = d.emptying;
    if (e.rest_moved) return restMoved(d);
    var found = figures(d);
    var bar = el('span', 'gl-bar', el('i'), {
      role: 'progressbar', 'aria-label': 'Moving its titles', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(e.percent),
    });
    bar.firstChild.style.width = e.percent + '%';
    var move = row('Moving its titles to the other disks',
      size(e.moved) + ' of ' + size(e.of) + ' moved. You get a message when you can unplug it.', keepUsing());
    var waits = e.silent && el('p', 'gl-note gl-amber', 'Plex isn’t answering, so nothing moves just now. It goes on by itself.');
    return [head(d, found), barFor(found), group([move, el('div', 'dk-go-bar', bar), speedRow(d)]), waits].concat(leftLines(d), refusedLine());
  }

  function empty(d) {
    return [
      withErrors(d, lead('You can unplug ' + d.name + ' now', 'It is empty, and leaves the list once it is unplugged.')),
      refusedLine(),
      el('div', 'ad-foot', [press('Use it again', 'use', function (b) { act('/use', 'use a disk again', b, 'Saving…'); }), done()]),
    ];
  }

  function restartLead(d) {
    return lead(d.name, d.name + ' is back, but mediaman can’t see it yet. Restart mediaman and it is there again.', true);
  }

  function away(d) {
    if (d.away.restart) return [restartLead(d), lostBar('Away')];
    var was = { emptying: 'mediaman goes on emptying it once it is back.', empty: 'It is empty, and leaves the list by itself.' }[d.away.was];
    var ask = MM.panel.disks.asked(d) && MM.panel.diskActions.question(d);
    var note = ask && MM.parts.note({ title: ask.title, text: ask.text, action: ask.actions });
    // By its key a redraw gives the focus back.
    if (note) {
      Array.prototype.forEach.call(note.querySelectorAll('button'), function (b, i) { b.setAttribute('data-k', 'answer-' + i); });
    }
    // As on its card: nothing on it, or another in its place, is told first.
    var first = d.away.was === 'empty' ? '' : d.away.replaced ? MM.panel.disks.replaced
      : d.away.answer === 'coming' ? MM.panel.disks.waits : '';
    return [
      note,
      // Where the focus on "Coming back" goes, by its key: the next button would end the wait.
      first && el('p', 'gl-note', first, { tabindex: '-1', 'data-k': 'answer-0' }),
      lead(d.name, 'Away since ' + since(d.away.since), true),
      lostBar('Away'),
      was && el('p', 'gl-note', was),
      group([speedRow(d), !ask && d.away.can_go && row('This disk is gone for good', 'If it broke or will never be plugged in again.',
        press('Gone for good', 'gone', function (b) { MM.panel.diskActions.gone(d, b); }))]),
      refusedLine(),
    ];
  }

  function gone(d) {
    if (d.gone.restart) return [restartLead(d), lostBar('Counted as gone')];
    return [
      lead(d.name, 'Counted as gone', true),
      lostBar('Counted as gone'),
      group([row('Take it off the list', 'If it ever comes back, you can add it again.', press('Take it off', 'off', function (b) {
        var target = '/api/disks/' + d.id;
        send(function () { return MM.api.delete(target); }, 'take a disk off the list', b, 'Removing…', toStorage);
      }))]),
      refusedLine(),
    ];
  }

  function healthy(d) {
    var found = figures(d);
    var holds = ['movie', 'tv', 'anime'].filter(function (k) { return (d.holds || []).indexOf(k) !== -1; })
      .map(function (k) { return KIND_WORDS[k]; });
    var share = d.shared === false && d.can_share && row('Use it for everything',
      'It holds only ' + (joined(holds) || 'its own libraries') + ' now. mediaman makes folders for the other libraries on it.',
      press('Use it for everything', 'share', function () { MM.panel.diskAdd.share(d.id); }));
    // Its button is as wide as its name, too wide to stand beside it on a phone.
    if (share) share.classList.add('dk-wide');
    var stop = d.can_stop && row('Stop using this disk',
      'mediaman moves its titles to the other disks first, then tells you when you can unplug it.',
      press('Stop using it', 'stop', function (b) { MM.panel.diskActions.stop(d, b); }));
    return [head(d, found), barFor(found), group([speedRow(d), keepsRow(d), share, nameRow(d), stop]), refusedLine()];
  }

  function body() {
    var d = listed();
    if (!d) {
      if (failed && !MM.panel.disks.pool()) {
        return [lead('Disk', ''), el('p', 'gl-note gl-amber', 'Couldn’t load this disk.', { role: 'alert' }),
          el('div', 'ad-foot', [press('Try again', 'retry', function () { failed = false; MM.panel.disks.again(); draw(true); }, true)])];
      }
      if (!read) return [el('p', 'gl-note ad-wait', [el('i', 'gl-spin', null, { 'aria-hidden': 'true' }), 'Looking…'], { role: 'status' })];
      return [lead('This disk is no longer listed', 'It may have been unplugged or taken off the list.'),
        el('div', 'ad-foot', [done()])];
    }
    if (d.state === 'gone') return gone(d);
    if (d.state === 'away') return away(d);
    if (d.state === 'empty') return empty(d);
    if (d.emptying) return emptying(d);
    return healthy(d);
  }

  /* *anyway* where what is drawn has changed without the reading having. */
  function draw(anyway) {
    if (id === null) return;
    var d = listed();
    // Another disk's speed changes where this one stands, and midnight what "today" means.
    var next = JSON.stringify([id, d, d && figures(d), d && reading(d), d && place(d), read, failed, refused,
      new Date().toDateString()]);
    if (!anyway && next === mark) return;
    mark = next;
    MM.panel.disks.redraw(root, body(), 'button');
    MM.you.retitle();
  }

  /* ── The page ── */

  function onShow() { return id !== null && MM.you.shown('disk'); }

  function schedule() {
    clearTimeout(timer);
    var d = listed();
    var busy = d && ((d.emptying && !d.emptying.rest_moved) || d.moving);
    timer = setTimeout(MM.api.poll(function () {
      if (!onShow()) return;
      if (!D.hidden) MM.panel.disks.again();
      schedule();
    }), busy ? LIVE_MS : IDLE_MS);
  }

  function leave() {
    id = null;
    typed = null;
    refused = '';
    clearTimeout(timer);
  }

  MM.you.frame('storage/disk', {
    title: function (path) {
      var found = MM.panel.disks.pool() && MM.panel.disks.listed(Number(path.split('/')[2]));
      return found ? found.name : null;
    },
  });

  D.addEventListener('mm:disks-read', function (e) {
    if (id === null) return;
    failed = e.detail.failed;
    draw();
  });
  D.addEventListener('mm:pool-read', function () {
    if (id === null) return;
    var was = listed() && (listed().emptying || listed().moving);
    read = true;
    failed = false;
    draw();
    if (!!was !== !!(listed() && (listed().emptying || listed().moving))) schedule();
  });
  D.addEventListener('mm:you-shown', function (e) {
    if (e.detail.group !== 'disk') return;
    var m = /^storage\/disk\/(\d+)$/.exec(e.detail.path);
    if (!m) return leave();
    if (id !== Number(m[1])) {
      typed = null;
      mark = '';
    }
    id = Number(m[1]);
    read = false;
    failed = false;
    refused = '';
    draw(true);
    MM.panel.disks.read();
    schedule();
  });
  D.addEventListener('mm:you-hidden', function (e) { if (e.detail.group === 'disk') leave(); });
})();
