/**
 * panel/libraries/home.js — the first view of Libraries: a row for each library, what needs a
 * person's hand, the titles with their own quality and the sync with Plex. With downloads switched
 * off on the server it is which libraries are looked after, their folders and the sync.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var COUNTS = ['', 'one', 'two', 'three', 'four', 'five'];
  var TINT = { movie: 'movies', tv: 'tv', anime: 'anime' };
  var INTERVALS = [['1', 'Every minute'], ['2', 'Every 2 minutes'], ['5', 'Every 5 minutes'], ['10', 'Every 10 minutes'],
    ['15', 'Every 15 minutes'], ['30', 'Every 30 minutes'], ['60', 'Every hour'], ['120', 'Every 2 hours'], ['0', 'Disabled']];
  var SETTINGS = ['library_sync_interval'];

  MM.save.keys('panel/libraries/home.js', SETTINGS);

  function places() { return MM.panel.places; }

  /* ── The sync ── */

  /* What a sync that did not read all of Plex says: the libraries it could not, the other items
     that failed, and libraries ticked that Plex no longer lists. */
  function whatFailed(res) {
    var names = res.unread || [], gone = res.gone || 0;
    var rest = res.errors - names.length - gone, said = [];
    if (names.length) {
      var one = names.length === 1;
      said.push('Couldn’t sync ' + F.join(names) + (one ? ', so it stays as it was.' : ', so they stay as they were.'));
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

  function syncNow(button, line) {
    var done = MM.parts.wait(button, 'Syncing…');
    MM.api.post('/api/library/sync').then(function (res) {
      var synced = (res && res.synced) || 0, failed = (res && res.errors) || 0;
      var items = synced.toLocaleString('en-GB') + (synced === 1 ? ' item' : ' items');
      if (failed) {
        done(failed.toLocaleString('en-GB') + ' failed');
        line.textContent = 'Last sync: ' + (synced ? 'synced ' + items : 'nothing synced') + '.';
        MM.parts.say((synced ? 'Synced ' + items : 'Nothing synced') + '. ' + whatFailed(res), { error: true });
      } else if (!synced) {
        done('0 synced');
        line.textContent = 'Last sync: nothing synced.';
        MM.parts.say('Nothing synced. Choose libraries to look after above.');
      } else {
        done('Synced');
        line.textContent = 'Synced ' + items + ' from Plex just now.';
      }
    }, function (err) {
      done('Failed');
      MM.parts.say(MM.api.messageOf(err, 'Library sync failed'), { error: true });
    });
  }

  function row(label, sub, control) {
    return el('div', 'setg-row', [el('div', null, [el('div', 'setg-row-lbl', label), sub]), el('div', null, control)]);
  }

  function syncParts(v) {
    var line = el('div', 'setg-row-sub', 'Never deletes anything.', { role: 'status' });
    var button = el('button', 'gl-btn', 'Sync now', { type: 'button', 'data-changes': '' });
    button.addEventListener('click', function () { syncNow(button, line); });
    var interval = MM.controls.choice({
      label: 'Sync interval',
      options: INTERVALS,
      value: '30',
      onChange: function (value) {
        MM.save.put({ library_sync_interval: value }, { control: v.interval, said: 'Sync interval saved' });
      }
    });
    // A value nobody offers, set elsewhere, keeps its place in the list.
    v.interval = {
      el: interval.el,
      rest: interval.rest,
      set: function (value) {
        var text = String(value);
        if (!Array.prototype.some.call(interval.el.options, function (o) { return o.value === text; })) {
          interval.el.appendChild(el('option', null, 'Every ' + text + ' minutes', { value: text }));
        }
        interval.set(text);
      }
    };
    return [
      el('h3', 'gl-title', 'Library sync'),
      el('div', 'gl-group', [
        row('Library and watch history from Plex', line, button),
        row('Sync interval', null, v.interval.el)
      ])
    ];
  }

  function readInterval(v) {
    MM.save.values().then(function (values) { v.interval.set(values.library_sync_interval); });
  }

  /* ── The libraries ── */

  function counted(kind) {
    var data = MM.panel.disks.data();
    var figures = data && data.storage && data.storage.kinds && data.storage.kinds[kind];
    return figures && figures.titles !== undefined ? F.plural(figures.titles, kind === 'movie' ? 'film' : 'show') : '';
  }

  function libraryRow(id) {
    var entry = F.library(id);
    var as = entry ? { kind: entry.kind } : F.libs.guess(id);
    var kind = F.libs.rulesKind(as.kind);
    var rules = entry && F.profile(entry.profile_id);
    var on = places().selected(id);
    var listed = F.libs.listed(id);
    // Of one left alone only a fault of its folder is told.
    var wrong = on || entry ? F.libs.trouble(id) : '';
    var word = wrong || (!on ? 'Left alone' : rules ? (F.bars.pickOf(rules) ? F.bars.word(rules) : 'Your own') : '');
    var name = el('span', 'gl-row__t space-c--' + (TINT[as.kind] || 'tv'), [
      el('b', null, [el('i'), F.libraryName(id)]),
      el('small', null, counted(as.kind)),
      el('small', wrong ? 'gl-amber' : null, word)
    ]);
    var few = el('span', 'lb-few', null, { 'aria-hidden': 'true' });
    var button = el('button', 'gl-row' + (on ? '' : ' is-off'), [name, few, MM.dom.icon('i-chevron-right')], {
      type: 'button', 'data-you-go': F.BASE + '/library-' + id
    });
    if (entry || listed) F.paintStrip(few, as.kind, 5);
    return button;
  }

  function libraries(v) {
    var all = F.libs.ids();
    var signature = JSON.stringify([all, all.map(function (id) {
      var entry = F.library(id);
      return [F.libraryName(id), entry && [entry.kind, F.profile(entry.profile_id)], places().selected(id),
        F.libs.trouble(id), counted(entry ? entry.kind : F.libs.guess(id).kind)];
    })]);
    if (signature === v.libsSignature) return;
    v.libsSignature = signature;
    var held = v.libs.contains(document.activeElement) && document.activeElement.getAttribute('data-you-go');
    if (all.length) {
      v.libs.replaceChildren.apply(v.libs, all.map(libraryRow));
    } else {
      v.libs.replaceChildren(el('div', 'setg-row', [
        el('div', null, [el('div', 'setg-row-lbl', 'No libraries yet'),
          el('div', 'setg-row-sub', 'Connect Plex, and its film and TV libraries show up here.')]),
        el('div', null, el('button', 'gl-btn', 'Connect Plex', { type: 'button', 'data-you-go': 'settings/connections/plex' }))
      ]));
    }
    var back = held && v.libs.querySelector('[data-you-go="' + held + '"]');
    if (back) back.focus({ preventScroll: true });
  }

  /* What Plex's absence, the libraries not set up yet and a folder NZBGet's cannot be found ask for. */
  function notes(v) {
    var all = F.libs.ids();
    var away = !F.plex.plex_available && all.length;
    var guesses = all.filter(function (id) { return !F.savedLibrary(id) && F.libs.guess(id).path; });
    var listed = all.filter(function (id) { return F.libs.listed(id) || F.library(id); }).length;
    var signature = JSON.stringify([away, guesses.map(F.libraryName), listed, F.finished.wrong()]);
    if (signature === v.notesSignature) return;
    v.notesSignature = signature;

    v.top.replaceChildren();
    if (away) {
      var note = MM.parts.note({
        title: 'Plex isn’t answering',
        text: 'The names are missing. Nothing is evicted meanwhile.',
        action: { label: 'Open Connections', go: 'settings/connections/plex' }
      });
      var again = el('button', 'gl-link', 'Try again', { type: 'button' });
      again.addEventListener('click', function () { F.load(); places().load({ fresh: true }); });
      note.appendChild(again);
      v.top.appendChild(note);
    }

    v.setup.replaceChildren();
    if (guesses.length) {
      var what = guesses.length === 1 ? F.libraryName(guesses[0])
        : (guesses.length === listed ? 'all ' : 'these ') + (COUNTS[guesses.length] || guesses.length);
      var use = el('button', 'gl-btn gl-btn--main', 'Use ' + what, { type: 'button', 'data-changes': '' });
      use.addEventListener('click', function () {
        guesses.forEach(F.libs.setUp);
        F.save(true);
      });
      v.setup.append(el('p', 'gl-note', 'Worked out from Plex. Open one to change it.'), use);
    }

    v.finished.replaceChildren();
    if (F.finished.wrong()) {
      v.finished.appendChild(el('div', 'gl-group', el('button', 'gl-row', [
        el('span', 'gl-row__t', ['Finished downloads', el('small', 'gl-amber', 'mediaman can’t find NZBGet’s finished folder')]),
        MM.dom.icon('i-chevron-right')
      ], { type: 'button', 'data-you-go': F.BASE + '/paths' })));
    }
  }

  /* ── With downloads off ── */

  function plain(v) {
    var found = places().list();
    var signature = found.map(function (l) { return l.id + ' ' + l.title; }).join('\n');
    if (signature === v.plainSignature) return;
    v.plainSignature = signature;
    v.libs.textContent = '';
    if (!found.length) {
      v.libs.appendChild(el('p', 'gl-note', v.message || 'Loading'));
      return;
    }
    found.forEach(function (library) {
      v.libs.appendChild(el('h3', 'gl-title', library.title));
      v.libs.appendChild(places().block(library.id).el);
    });
  }

  /* ── The view ── */

  var homeView = null;

  F.register('home', {
    title: function () { return 'Libraries'; },
    build: function (v) {
      homeView = v;
      v.body.textContent = '';
      v.libsSignature = v.notesSignature = v.plainSignature = v.data = null;
      if (!F.engine) {
        v.libs = el('div', 'lb-blocks');
        v.body.append.apply(v.body, [v.libs].concat(syncParts(v)));
      } else {
        v.top = el('div', 'lb-alerts');
        v.libs = el('div', 'gl-group lb-libs');
        v.setup = el('div', 'lb-setup');
        v.finished = el('div', 'lb-mend');
        v.missing = el('div', 'lb-missing');
        v.own = el('div', 'gl-group lb-own');
        v.body.append.apply(v.body, [
          v.top, v.libs,
          el('p', 'gl-note', ['How much stays free is set in ',
            el('button', 'gl-link lb-in', 'Disk space', { type: 'button', 'data-you-go': 'storage' })]),
          v.setup, v.finished, v.missing,
          el('h3', 'gl-title', 'Titles with their own quality'), v.own
        ].concat(syncParts(v)));
      }
      readInterval(v);
    },
    sync: function (v) {
      if (!F.engine) { plain(v); return; }
      // A new read brings new figures of what a setting keeps out and where NZBGet puts downloads.
      if (v.data !== F.data) {
        v.data = F.data;
        F.finished.read().then(function () { v.notesSignature = null; notes(v); });
        F.notTaken.paintRow(v.missing);
      }
      libraries(v);
      notes(v);
      F.titles.paint(v.own);
    }
  });

  /* The places are read, and with them the disks, each time the page is come to. */
  function come(e) {
    if (!e.detail || e.detail.group !== 'libraries') return;
    if (homeView) readInterval(homeView);
    places().load().then(function (got) {
      F.message = got.message;
      F.renderAll();
    });
  }

  F.init();
  document.addEventListener('mm:you-shown', come);
})();
