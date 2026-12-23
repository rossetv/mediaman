/* What a press on a row of Downloads does. It shows at once and is never sent twice. Cancel is
 * sent at the press, and its Undo asks again for what it stopped; Clear is sent only when its
 * message with Undo goes; what cannot be undone asks or shows first.
 *
 *   MM.downloads.press(act, item, host)   *act* is the button's data-act (list.js)
 *   MM.downloads.visible(items)           the items as drawn while something waits to be sent
 *
 * *host* is the panel: {state: {open, pressed, busy, errors, lost, answered, plans}, redraw(how), how as for MM.dom.moving,
 * take(answer, key), reread(), hurry(key, act), refocus(key), shows(key), say(words)}. Needs core/api.js, dom.js, later.js,
 * reauth.js and ui-feedback.js.
 * What was sent is told to the page as mediaman:poll:now, for all that shows the title to read again.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;

  var ANSWERS = ['use', 'remove', 'give', 'clear_others']; // to what is asked of a kept copy
  var FAILED = 'That didn’t go through. Nothing was changed.';
  var pending = {}; // by item key: what is said and not yet answered, {seasons: the picked, or null}

  function address(key, path) { return '/api/downloads/' + encodeURIComponent(key) + path; }

  D.visible = function (items) {
    return items.reduce(function (out, item) {
      var waits = pending[item.key];
      if (!waits) out.push(item);
      else if (waits.seasons) {
        var left = (item.seasons || []).filter(function (s) { return waits.seasons.indexOf(s.n) < 0; });
        out.push(Object.assign({}, item, { seasons: left, can: item.can.filter(function (c) { return c !== 'stop'; }) }));
      }
      return out;
    }, []);
  };

  function refused(key, err, host, item) {
    host.state.errors[key] = window.MM.api.messageOf(err, FAILED);
    // Said until the server answers again (panel.js).
    host.state.lost[key] = !!err && err.status === 0;
    // What is asked now is another question than the one answered.
    if (err && (err.error === 'gone' || (err.error === 'changed' && item && (item.kept || item.folders)))) host.reread();
  }

  /* What was to go has not: the row that says so may be scrolled away, or the panel shut. */
  function tell(item, host) {
    window.UIFeedback.error(item.title + ': ' + host.state.errors[item.key]);
  }

  /* The answer is the list as it now is, and whatever else shows the title is out of date. */
  function took(answer, host, key) {
    host.take(answer, key);
    document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'panel' } }));
  }

  function send(act, item, path, body, host, words) {
    var key = item.key;
    var state = host.state;
    state.busy[key] = act;
    state.pressed = key;
    delete state.errors[key];
    host.redraw('mine');
    window.MM.reauth.run(function () { return window.MM.api.post(address(key, path), body); }, words).then(function (answer) {
      delete state.busy[key];
      delete state.plans[key];
      if (state.open === key && D.holds(item)) state.open = null;
      if (item.kept && ANSWERS.indexOf(act) >= 0) answered(act, item, host, answer);
      took(answer, host, key);
      if (act === 'look' || act === 'another' || act === 'smaller') host.hurry(key, act);
    }, function (err) {
      delete state.busy[key];
      // Backed out of the password: the plan stays as it was.
      if (err && err.error !== 'reauth_cancelled') {
        // The list changed under the plan: nothing went, and the new one is shown.
        if (err.error === 'changed' && err.data.room) state.plans[key] = err.data.room;
        else delete state.plans[key];
        refused(key, err, host, item);
      }
      host.redraw();
      // A row in sight says it itself.
      if (state.errors[key] && ANSWERS.indexOf(act) >= 0 && !(item.kept && host.shows(key))) tell(item, host);
    });
  }

  /* What became of a copy that was asked about, for who cannot see the row change. */
  function answered(act, item, host, answer) {
    var kept = item.kept;
    host.state.answered[item.key] = act === 'remove' && kept.more ? (host.state.answered[item.key] || 0) + 1 : 0;
    var words = act === 'use' ? (kept.evicts ? 'Room is made for ' + item.title + '.'
        : item.title + (answer.waits ? ' waits for room.' : ' is being put in its place.'))
      : act === 'remove' ? (kept.found ? 'Looking for another copy of ' + item.title + '.' : 'The download is removed.') + (kept.more ? ' Another copy is asked about.' : '')
      : act === 'give' ? (answer.waits ? 'It waits for room in ' : 'It is being put in ') + kept.give.show + '.'
      : (answer.removed === 1 ? 'One download is' : answer.removed + ' downloads are') + ' removed.'
        + (!answer.stay ? '' : answer.stay === 1 ? ' One stays, as that has changed.' : ' ' + answer.stay + ' stay, as that has changed.');
    if (words) host.say(words);
  }

  /* Out of the list at once, sent when the message with Undo goes. */
  function late(item, message, path, body, seasons, host) {
    var key = item.key;
    pending[key] = { seasons: seasons };
    delete host.state.errors[key];
    var done = window.MM.later(message, { method: 'POST', url: address(key, path), body: body }, function () {
      delete pending[key];
      host.redraw();
      host.refocus(key);
    });
    host.redraw('mine');
    done.then(function (answer) {
      if (!answer) return;
      delete pending[key];
      took(answer, host);
    }, function (err) {
      delete pending[key];
      refused(key, err, host);
      host.redraw();
      tell(item, host);
    });
  }

  function rowOf(answer, key) {
    return (answer.items || []).filter(function (i) { return i.key === key; })[0] || null;
  }

  function isHere(row) { return !!row && (row.state === 'ready' || row.state === 'almost_ready' || !!row.arriving); }

  function numbersOf(row, are) {
    return ((row && row.episodes) || []).filter(function (e) { return are.indexOf(e.state) >= 0; }).map(function (e) { return e.n; });
  }

  /* What became of a cancel, by the list before and after it: {all: it was all in already, some:
     how many episodes were, left: those stopped, null where the list does not name them}. */
  function outcome(item, after, seasons) {
    var asked = seasons ? [] : numbersOf(item, ['moving', 'waits']);
    if (!asked.length) return { all: !seasons && !item.play && item.season !== null && isHere(after), some: 0, left: null };
    var now = after && after.season === item.season ? numbersOf(after, ['ready', 'moving']) : [];
    var left = asked.filter(function (n) { return now.indexOf(n) < 0; });
    return { all: !left.length, some: asked.length - left.length, left: left };
  }

  /* Asks again for what a cancel stopped: a viewer their request, an admin the very episodes. */
  function askAgain(item, act, numbers, left) {
    var id = /^(movie|tv)-(\d+)/.exec(item.key);
    if (act === 'forget') {
      var ask = { media_type: id[1], tmdb_id: Number(id[2]), title: item.title };
      if (numbers.length) ask.seasons = numbers;
      return window.MM.api.post('/api/search/download', ask);
    }
    var url = '/api/watch/manage/tmdb-' + id[0] + '/wanted';
    if (!numbers.length) return window.MM.api.post(url, { wanted: true });
    // With none of it here, all of the season was wanted, what is still to air too.
    var only = left && item.ready > 0 ? left : typeof item.episode === 'number' ? [item.episode] : null;
    return numbers.reduce(function (before, n) {
      return before.then(function () {
        return window.MM.api.post(url, only ? { wanted: true, season: n, episodes: only } : { wanted: true, season: n });
      });
    }, Promise.resolve());
  }

  /* Out of the list and sent at once; what is said of it is what the answer shows. */
  function cancel(act, item, message, body, seasons, host) {
    var key = item.key;
    var numbers = act === 'forget' ? named(item, null) : body.seasons || [];
    function undo(left) {
      askAgain(item, act, numbers, left).then(function () {
        window.UIFeedback.toast('Getting ' + item.title + ' again');
      }, function (err) {
        window.UIFeedback.error(item.title + ': ' + window.MM.api.messageOf(err, FAILED));
      }).then(function () {
        document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'undo' } }));
        host.refocus(key);
      });
    }
    function failed(err) {
      refused(key, err, host);
      host.redraw();
      tell(item, host);
    }
    pending[key] = { seasons: seasons };
    delete host.state.errors[key];
    host.redraw('mine');
    window.MM.api.post(address(key, '/' + act), body).then(function (answer) {
      delete pending[key];
      var came = outcome(item, rowOf(answer, key), seasons);
      took(answer, host);
      if (came.all) { window.UIFeedback.toast(item.title + ' is already here'); return; }
      // Another copy of what is here is no title to ask for again.
      window.UIFeedback.toast(came.some ? item.title + ': ' + came.some + ' arrived, the rest is cancelled' : message, item.copy ? {} : {
        action: { label: 'Undo', onClick: function () { undo(came.left); } }
      });
    }, function (err) {
      delete pending[key];
      if (['importing', 'changed', 'gone'].indexOf(err && err.error) < 0) { failed(err); return; }
      // It may have come in while it was pressed.
      window.MM.api.get('/api/downloads').then(function (answer) {
        if (!isHere(rowOf(answer, key))) { failed(err); return; }
        took(answer, host);
        window.UIFeedback.toast(item.title + ' is already here');
      }, function () { failed(err); });
    });
  }

  function seasonsSaid(numbers) {
    var names = numbers.filter(function (n) { return n !== 0; });
    var said = names.length ? (names.length > 1 ? 'seasons ' + names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] : 'season ' + names[0]) : '';
    if (names.length === numbers.length) return said;
    return said ? said + ' and the specials' : 'the specials';
  }

  /* The seasons Stop names, as the route asks of a show: those ticked, else the one the row is all
     in, else all it lists. A film names none, nor a show only searched for another copy. */
  function named(item, picked) {
    if (picked) return picked;
    if (typeof item.season === 'number') return [item.season];
    return (item.seasons || []).map(function (s) { return s.n; });
  }

  /* *picked*: the seasons left ticked in the dialog, or null where none was asked. */
  function stop(item, picked, host) {
    var seasons = picked && picked.length < item.seasons.length ? picked : null;
    var all = named(item, picked);
    var message;
    if (seasons) message = item.title + ': ' + seasonsSaid(seasons) + (seasons.length > 1 ? ' are' : ' is') + ' cancelled';
    else if (D.searched(item)) message = 'Not looking for ' + item.title + ' any more';
    // A show with episodes in the library stays followed.
    else message = item.title + ' is cancelled' + (item.kind === 'show' && item.ready > 0 ? '. Any new episodes still come.' : '');
    if (item.kept && !item.kept.found) message += message.slice(-1) === '.' ? ' The copy kept for it goes too.' : ', and the copy kept for it goes too';
    cancel('stop', item, message, all.length ? { seasons: all } : {}, seasons, host);
  }

  /* The product's confirm, with a box for each season: resolves with those ticked, or null. */
  function pickSeasons(item) {
    var answer = window.UIFeedback.confirm({
      title: 'Stop looking for ' + item.title + '?',
      body: 'Pick the seasons you don’t want any more. Nothing you have is deleted.',
      confirmLabel: 'Stop looking'
    });
    var cards = document.querySelectorAll('.ui-confirm-card');
    var card = cards[cards.length - 1];
    var boxes = item.seasons.map(function (s) {
      var id = 'dlp-season-' + s.n;
      var box = el('input', '', null, { type: 'checkbox', id: id, value: String(s.n) });
      box.checked = true;
      return box;
    });
    var list = el('div', 'keep-season-list dlp-picks', item.seasons.map(function (s, i) {
      var name = s.n === 0 ? 'Specials' : 'Season ' + s.n;
      return el('div', 'keep-season-item', [
        boxes[i], el('label', 'keep-season-name', name, { 'for': boxes[i].getAttribute('id') }),
        el('span', 'keep-all-note', D.seasonCount(item, s))
      ]);
    }));
    card.insertBefore(list, card.querySelector('.ui-confirm-actions'));
    var yes = card.querySelector('.ui-confirm-actions').lastElementChild;
    list.addEventListener('change', function () { yes.disabled = !boxes.some(function (b) { return b.checked; }); });
    return answer.then(function (ok) {
      if (!ok) return null;
      return boxes.filter(function (b) { return b.checked; }).map(function (b) { return Number(b.getAttribute('value')); });
    });
  }

  function plan(item, host) {
    var key = item.key;
    var state = host.state;
    state.busy[key] = 'room';
    delete state.errors[key];
    host.redraw('mine');
    window.MM.api.get(address(key, '/room')).then(function (answer) {
      delete state.busy[key];
      state.plans[key] = answer;
      host.redraw();
    }, function (err) {
      delete state.busy[key];
      refused(key, err, host);
      host.redraw();
    });
  }

  /* A long release name may break after a dot: a dialog would let it run out of its box. */
  function wraps(name) { return name.replace(/[._]/g, '$&\u200b'); }

  /* What is asked before a yes to the copy the row shows, or null where it ends nothing. */
  function question(item) {
    var kept = item.kept;
    var room = kept.evicts ? 'Titles nobody has kept may be removed to make room for ' + item.title + '.' : '';
    var picked = kept.stops_pick ? 'stops the copy someone picked: ' + wraps(kept.pick) + '.' : '';
    function ask(title, body, label) {
      return { title: title, body: body.filter(Boolean).join(' '), confirmLabel: label, confirmVariant: 'danger' };
    }
    var also = picked && 'It also ' + picked;
    if (kept.replaces.length) {
      var goes = wraps(kept.file) + ' takes the place of the copy of ' + item.title + ' in your library, which is deleted.';
      return ask('Replace the copy you have?', [goes, room, also], 'Replace it');
    }
    if (room) return ask('Make room and use it?', [room, also], 'Make room');
    return picked ? ask('Stop the picked copy?', ['Using ' + wraps(kept.file) + ' ' + picked], 'Use it') : null;
  }

  /* The very copy the row shows, and what it said goes for it: a file, or titles to make room. */
  function use(item, host) {
    var kept = item.kept;
    send('use', item, '/use', { download: kept.download, replaces: kept.replaces, evicts: kept.evicts }, host);
  }

  D.press = function (act, item, host) {
    var key = item.key;
    var state = host.state;
    if (state.busy[key] || pending[key]) return;
    switch (act) {
      case 'resume':
      case 'look':
        if (act === 'look' && item.looking) return;
        send(act, item, '/' + act, {}, host);
        return;
      case 'another':
      case 'smaller':
        send(act, item, '/another', { smaller: act === 'smaller' }, host);
        return;
      case 'room':
        plan(item, host);
        return;
      case 'room-no':
        delete state.plans[key];
        host.redraw('mine');
        return;
      case 'make':
        send(act, item, '/room', { plan: state.plans[key].plan }, host, {
          title: 'Confirm it’s you', descText: 'Enter your password to delete these titles.',
          confirmLabel: 'Delete', confirmVariant: 'danger'
        });
        return;
      case 'use':
        var asked = question(item);
        if (!asked) { use(item, host); return; }
        window.UIFeedback.confirm(asked).then(function (yes) { if (yes && !state.busy[key]) use(item, host); });
        return;
      case 'give':
        var give = item.kept.give;
        var gives = function () { send('give', item, '/give', { download: item.kept.download, evicts: give.evicts }, host); };
        if (!give.evicts) { gives(); return; }
        window.UIFeedback.confirm({
          title: 'Make room and put it there?', confirmLabel: 'Make room', confirmVariant: 'danger',
          body: 'Titles nobody has kept may be removed to make room for it in ' + give.show + '.'
        }).then(function (yes) { if (yes && !state.busy[key]) gives(); });
        return;
      case 'clear_others':
        var all = item.kept.others;
        window.UIFeedback.confirm({
          title: 'Remove ' + all.downloads.length + ' downloads?',
          body: 'It deletes ' + all.downloads.length + ' copies of ' + all.show + (all.bytes ? ' (' + D.gb(all.bytes) + ')' : '') + ', kept for ' + item.title + '. '
            + all.show + ' has a file of each already, which stays. You can’t get the copies back.',
          confirmLabel: D.clears(all),
          confirmVariant: 'danger'
        }).then(function (yes) {
          if (yes && !state.busy[key]) send(act, item, '/clear-others', { downloads: all.downloads }, host);
        });
        return;
      case 'remove':
        // Nothing is deleted with a release that was only found.
        if (item.kept && item.kept.found) { send(act, item, '/remove', { download: item.kept.download }, host); return; }
        var bytes = item.kept ? item.kept.bytes : item.size && item.size.total;
        var many = item.leftovers;
        window.UIFeedback.confirm({
          title: many ? 'Remove these ' + many + ' downloads?' : item.folders > 1 ? 'Remove these downloads?' : 'Remove this download?',
          body: many ? 'It deletes the ' + many + ' videos that were kept for ' + item.title + '. You can’t get them back.'
            : item.kept
            ? 'It deletes ' + wraps(item.kept.file) + (bytes ? ' (' + D.gb(bytes) + ')' : '') + ', kept for ' + item.title + '. You can’t get it back.'
            : item.folders ? 'It deletes ' + item.title + ' (' + D.gb(bytes) + ') with the videos in ' + (item.folders > 1 ? 'them' : 'it') + '. You can’t get them back.'
            : 'It deletes the ' + (bytes ? D.gb(bytes) + ' ' : '') + 'video that was kept for ' + item.title + '. You can’t get it back.',
          confirmLabel: 'Remove',
          confirmVariant: 'danger'
        }).then(function (yes) {
          if (yes && !state.busy[key]) send(act, item, '/remove', item.kept ? { download: item.kept.download } : {}, host);
        });
        return;
      case 'stop':
        if (item.seasons && item.seasons.length > 1) {
          pickSeasons(item).then(function (picked) {
            if (!picked || !picked.length || pending[key]) return;
            stop(item, picked, host);
          });
          return;
        }
        stop(item, null, host);
        return;
      case 'forget':
        cancel('forget', item, 'Request cancelled', {}, null, host);
        return;
      case 'clear':
        late(item, 'Cleared', '/clear', {}, null, host);
    }
  };
})();
