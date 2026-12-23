/**
 * settings/downloading/home.js — Downloading's first view: one card that says whether
 * mediaman can download and, if not, what is wrong with the fix in it, then the indexers,
 * NZBGet and the libraries.
 *
 * D.data is the server's read. Its problems come in the order to show; the first that will
 * not pass by itself leads the card, and the rest are its lines. The card is changed part by
 * part, so what is typed into its field stays while the rest of the page moves on.
 *
 * Load after core.js and words.js; fix.js and run.js are used once a view is drawn, indexer.js
 * once NZBGet's settings are changed.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  var BASE = 'settings/downloading';
  var API = '/api/engine/downloading';
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';
  var WHY = 'Your password makes sure nobody else can change where your downloads go.';
  var STATIONS = ['find', 'get', 'file'];
  var ICONS = { find: 'i-magnifying-glass', get: 'i-download', file: 'i-folder-tree' };
  var BADGES = { ok: 'i-check', bad: 'i-xmark' };
  var KIND_ICONS = { movie: ['i-film', 'orange'], tv: ['i-tv', 'blue'], anime: ['i-star', 'purple'] };
  var TONES = { ok: ['ok', 'Working'], care: ['warn', 'Needs a look'], bad: ['err', 'Not working'], off: ['off', 'Off'] };
  var SHOWN_INDEXERS = 6;
  var SHOWN_HELD = 3;

  var view = null;
  var busy = null; // {act, label, check}: the press under way
  var tried = {}; // problems a press of ours did not clear
  var said = null; // {key, text}: why a press on the lead failed
  var change = { refused: null }; // why NZBGet's settings were not changed, until the next step is taken
  var checked = null; // the read a check of everything answered with
  var allIndexers = false;
  var allHeld = false;
  var typed = null; // {key, value}: typed into the early card's field, until that field is drawn again
  var heldWidth = 0; // the window's width as the card's height was held

  /* ── Small parts ── */

  var esc = D.esc;
  var ico = D.ico;

  function still() { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }

  /* From the height *from* to what it now has. */
  function grow(el, from) {
    var to = el.offsetHeight;
    if (!from || from === to || still() || !el.animate) return;
    el.animate([{ height: from + 'px' }, { height: to + 'px' }], { duration: 250, easing: 'cubic-bezier(.2,.8,.2,1)' });
  }

  function part(name) { return view.body.querySelector('[data-' + name + ']'); }

  /* Writes *html* where it differs, keeping the focus on the same button or link. */
  function set(el, html) {
    if (el.dlgHtml === html) return;
    var had = el.contains(document.activeElement) ? document.activeElement : null;
    var name = had && ['data-act', 'data-you-go'].filter(function (a) { return had.hasAttribute(a); })[0];
    el.dlgHtml = html;
    el.innerHTML = html;
    if (!name) return;
    var again = el.querySelector('[' + name + '="' + had.getAttribute(name) + '"]');
    if (again) again.focus({ preventScroll: true });
  }

  function say(text) {
    var el = part('say');
    if (el) el.textContent = text;
  }

  function keyOf(p) { return p.code + '|' + p.about + '|' + p.id; }

  function problems(data) { return Array.isArray(data.problems) ? data.problems : []; }

  function indexer(id) {
    return D.data.indexers.filter(function (i) { return i.id === id; })[0] || null;
  }

  /* ── The three marks ── */

  function marks(data) {
    var all = problems(data);
    var out = STATIONS.map(function (station) {
      var here = all.filter(function (p) { return p.at === station; });
      if (here.some(function (p) { return p.level === 'setup'; })) return 'none';
      if (here.some(function (p) { return W.tone(p) === 'bad'; })) return 'bad';
      if (station !== 'find' && !data.nzbget) return 'none';
      if (station === 'file' && all.some(function (p) { return p.at === 'get' && p.level === 'stop'; })) return 'wait';
      return here.some(function (p) { return p.level !== 'wait'; }) ? 'care' : 'ok';
    });
    // Something in the way that names no mark: none of them can be called fine.
    if (all.some(function (p) { return (p.level === 'stop' || p.level === 'setup') && STATIONS.indexOf(p.at) < 0; })) {
      out = ['wait', 'wait', 'wait'];
    }
    if (busy && busy.check) {
      var what = busy.check.what;
      out = out.map(function (state, i) {
        return what === 'all' || (what === 'indexer' && i === 0) || (what === 'nzbget' && i === 1) ? 'busy' : state;
      });
    }
    return out;
  }

  /* With *state* every mark is drawn in it, with no badge; else setMarks draws each its own. */
  function routeHtml(state) {
    return '<div class="dlg-route" aria-hidden="true">' + STATIONS.map(function (station, i) {
      return (i ? '<span class="dlg-ln"></span>' : '') + '<span class="dlg-mk' + (state ? ' is-' + state : '') + '">' +
        ico(ICONS[station]) + (state ? '<i hidden></i>' : '<i></i>') + '</span>';
    }).join('') + '</div>';
  }

  /* In place, so a mark's colour moves to the new one. */
  function setMarks(el, states) {
    var lines = el.querySelectorAll('.dlg-ln');
    Array.prototype.forEach.call(el.querySelectorAll('.dlg-mk'), function (mark, i) {
      var state = states[i];
      if (mark.getAttribute('data-state') === state) return;
      mark.setAttribute('data-state', state);
      mark.className = 'dlg-mk is-' + state;
      var badge = mark.querySelector('i');
      var sign = BADGES[state] ? ico(BADGES[state]) : state === 'care' ? '<b>!</b>' : '';
      badge.innerHTML = sign;
      badge.hidden = !sign;
      if (lines[i]) lines[i].className = 'dlg-ln' + (state === 'ok' || state === 'care' ? ' is-on' : '');
    });
  }

  /* ── The card ── */

  function headHtml(lead, title, paragraphs, error) {
    return (lead ? '<span class="dlg-lead is-' + lead[0] + '">' + esc(lead[1]) + '</span>' : '') +
      '<h3 class="dlg-now__t" tabindex="-1">' + esc(title) + '</h3>' +
      paragraphs.filter(Boolean).map(function (text) { return '<p>' + esc(text) + '</p>'; }).join('') +
      (error ? '<p class="fld-sub is-err" role="alert">' + esc(error) + '</p>' : '');
  }

  /* *held*: nothing answers a press yet. */
  function actHtml(act, held) {
    var verb = act[0].split(':')[0];
    var cls = 'btn btn--' + act[2];
    if (verb === 'go') {
      return '<button type="button" class="' + cls + '" data-you-go="' + esc(act[0].slice(3)) + '">' + esc(act[1]) + '</button>';
    }
    if (verb === 'visit') {
      var url = ((D.data || D.known).nzbget || {}).url;
      return /^https?:\/\//i.test(url || '') ? '<a class="' + cls + '" href="' + esc(url) +
        '" target="_blank" rel="noopener noreferrer">' + esc(act[1]) + '</a>' : '';
    }
    var mine = busy && busy.label && busy.act === act[0];
    return '<button type="button" class="' + cls + '" data-act="' + esc(act[0]) + '"' +
      (busy || held ? ' aria-disabled="true"' : '') + '>' +
      (mine ? '<span class="btn-spinner" aria-hidden="true"></span>' + busy.label : esc(act[1])) + '</button>';
  }

  function rowsHtml(data, list) {
    if (!list.length) return '';
    return '<ul class="dlg-also">' + list.map(function (p) {
      var words = W.problem(p, data);
      var away = p.code === 'not_moved_over';
      var to = away ? ' data-act="put-away"' : words.to ? ' data-you-go="' + esc(words.to) + '"' : '';
      var tag = to ? 'button' : 'div';
      return '<li><' + tag + (to ? ' type="button"' : '') + ' class="dlg-also__b"' + to + '>' +
        '<span class="conn-dot ' + TONES[words.tone][0] + '" aria-hidden="true"></span><span class="dlg-also__t">' + esc(words.title) +
        (words.brief && words.brief !== words.title ? '<small>' + esc(words.brief) + '</small>' : '') + '</span>' +
        (to ? ico('i-chevron-right', 'yo-row__chev') : '') + '</' + tag + '></li>';
    }).join('') + '</ul>';
  }

  function ready(data, waits) {
    var last = data.last_run;
    // When a download last went the whole way: one of the library's, or a real download tried here.
    var through = [data.proven_at, last && last.ok && last.at].filter(Boolean)
      .sort(function (a, b) { return new Date(b) - new Date(a); })[0];
    var failed = !!last && !last.ok && !(through && new Date(through) > new Date(last.at));
    var proven = through && !failed ? 'A real download last went through on ' + W.dayOf(through) + '.' : '';
    var unheard = waits.filter(function (p) { return p.code !== 'nzbget_second' && (p.at === 'find' || p.at === 'get'); });
    var text = [];
    if (checked === data) {
      text.push((data.unchecked || []).length ? 'Not everything could be checked just now.'
        : 'Checked just now.' + (unheard.length ? '' : ' Everything answers.'));
      text.push(proven);
    } else if (proven) {
      text.push(proven);
      var looked = data.indexers.map(function (i) { return i.read_at || i.searched_at; }).filter(Boolean)
        .sort(function (a, b) { return new Date(b) - new Date(a); })[0];
      text.push(looked ? 'Last looked for new releases ' + W.ago(looked, data.now) + '.' : 'Nothing has been looked for yet.');
    } else if (!last) {
      var asked = data.indexers.every(function (i) { return i.state !== 'new'; });
      var heard = !unheard.length && asked && data.nzbget && data.nzbget.answered_at;
      text.push((heard ? 'Everything answers. ' : '') + 'One real download proves the whole way works.');
    }
    if (failed) text.push('The last real download, on ' + W.dayOf(last.at) + ', didn’t work.');
    text = text.filter(Boolean).join(' ');
    return {
      key: 'ready',
      text: text,
      head: headHtml(null, 'Ready to download', [text]),
      acts: [['test', 'Try a real download', proven ? 'secondary' : 'primary'], ['check:all', 'Check now', 'ghost']]
    };
  }

  function leadCard(data, p) {
    var key = keyOf(p);
    var words = W.problem(p, data, { again: tried[key] });
    var acts = words.acts;
    var todo = words.todo;
    // NZBGet took the Resume and is paused all the same.
    if (p.code === 'nzbget_paused' && tried[key]) {
      todo = 'NZBGet is still paused. Resume it there; its settings may hold an error.';
      acts = [['visit', 'Open NZBGet', 'primary'], ['check:nzbget', 'Check again', 'ghost']];
    }
    var form = words.form;
    return {
      // A field stays while the problem changes under it, as long as it is the same one.
      key: form ? [p.about, p.id, form.field, form.label].join('|') : key,
      head: headHtml(words.lead, words.title, [words.text, todo, busy && busy.note], said && said.key === key ? said.text : ''),
      fix: form && {
        id: 'dlg-fix', field: form.field, label: form.label, value: form.value, help: form.help, submit: form.submit,
        scheme: form.save === 'nzbget_url' ? 'http' : form.save === 'indexer_url' ? 'https' : null,
        send: function (value) { return send(p, form, value); }
      },
      acts: acts
    };
  }

  /* A refused change of NZBGet's settings takes the card's place, with what can be done next. */
  function refusedCard(list) {
    var a = D.sub.refusedAway(change);
    var resume = a.acts.some(function (act) { return act[0] === 'resume'; });
    return {
      key: a.key,
      head: headHtml(null, a.title, a.text, said ? said.text : ''),
      acts: a.acts,
      // The card stands for what the change was to end, and for the pause where it offers Resume.
      rows: rowsHtml(D.data, list.filter(function (p) {
        return p.code !== D.sub.about(change.refused) && !(resume && p.code === 'nzbget_paused');
      }))
    };
  }

  function cardOf(data) {
    var all = problems(data);
    if (change.refused && D.sub.refused(change)) return refusedCard(all);
    var need = all.filter(function (p) { return p.level !== 'wait'; });
    var waits = all.filter(function (p) { return p.level === 'wait'; });
    var card;
    if (data.state === 'trial') {
      card = {
        key: 'trial',
        head: headHtml(['care', 'Rehearsing'], 'Looking, but not downloading', ['mediaman was started in rehearsal: it searches up to 40 times a day and fetches nothing. That is changed where mediaman is installed, not here.'])
      };
      card.rows = rowsHtml(data, all);
      return card;
    }
    if (need.length) {
      card = leadCard(data, need[0]);
      if (need[0].level === 'warn') {
        // Its own "Check again" stands for "Check now": two would read as one said twice.
        var checks = card.acts.some(function (act) { return act[0] === 'check:all' || act[0] === 'check:nzbget'; });
        card.acts = card.acts.concat([['test', 'Try a real download', 'ghost']], checks ? [] : [['check:all', 'Check now', 'ghost']]);
      }
    } else if (busy && busy.check && busy.check.what === 'all') {
      card = {
        key: 'checking',
        head: headHtml(null, 'Checking…', ['Asking NZBGet and your indexers.']),
        acts: [['test', 'Try a real download', 'secondary'], ['check:all', 'Check now', 'ghost']]
      };
    } else if (data.state !== 'ready' || !Array.isArray(data.problems)) {
      card = {
        key: 'unsure',
        head: headHtml(['care', 'Not sure'], 'mediaman can’t say whether it can download', ['Check again to ask it.']),
        acts: [['check:all', 'Check now', 'primary']],
        marks: ['wait', 'wait', 'wait']
      };
    } else {
      card = ready(data, waits);
    }
    card.rows = rowsHtml(data, need.slice(1).concat(waits));
    return card;
  }

  function cardHtml(fade, route, head, fix, acts, rows) {
    return '<div class="dlg-now__in' + (fade ? ' fade-in' : '') + '"><div class="dlg-now__top">' + route +
      '<div class="dlg-now__txt"><div data-head>' + head + '</div><div data-fix>' + fix + '</div></div></div>' +
      '<div data-more></div><div data-acts>' + acts + '</div><div data-rows>' + rows + '</div></div>';
  }

  function actsHtml(acts, held) {
    return acts && acts.length ? '<div class="dlg-acts">' + acts.map(function (act) { return actHtml(act, held); }).join('') + '</div>' : '';
  }

  /* The height held so that nothing moves as the answer comes is let go where nothing under the
     card is being read: the view come to again, another card in its place, another width. */
  function release() {
    var now = view && part('now');
    if (now) now.style.minHeight = '';
  }

  /* What the early card's field takes back when it is drawn again as *key*. */
  function typedFor(key) { return typed && typed.key === key ? typed.value : ''; }

  function paintCard(card, take) {
    var now = part('now');
    var was = now.offsetHeight;
    var before = now.getAttribute('data-key');
    var had = now.contains(document.activeElement);
    var fresh = before !== card.key;
    if (fresh) {
      if (before) release();
      now.setAttribute('data-key', card.key);
      now.innerHTML = cardHtml(!!before, routeHtml(), '', '', '', '');
      if (card.fix) {
        var form = D.fix(card.fix);
        if (typedFor(card.key)) {
          form.querySelector('.inp').value = typed.value;
          form.querySelector('.inp-wrap').classList.add('is-typed');
          typed = null;
        }
        part('fix').appendChild(form);
      }
    }
    set(part('head'), card.head);
    setMarks(now.querySelector('.dlg-route'), card.marks || marks(D.data));
    if (card.more) card.more(part('more'), fresh);
    set(part('acts'), actsHtml(card.acts));
    set(part('rows'), card.rows || '');
    if (before) grow(now, was);
    var title = now.querySelector('.dlg-now__t');
    // What was focused has gone with its part of the card: the card's title takes over.
    if (title && (take || had && !now.contains(document.activeElement))) title.focus({ preventScroll: true });
  }

  /* ── The groups under it ── */

  function dot(tone) {
    return TONES[tone] ? '<span class="conn-dot ' + TONES[tone][0] + '" aria-hidden="true"></span><span class="sr-only">' + TONES[tone][1] + '</span>' : '';
  }

  function row(to, tile, name, line, dim) {
    return '<button type="button" class="yo-row dlg-row' + (dim ? ' is-dim' : '') + '" data-you-go="' + to + '">' + tile +
      '<span class="yo-row__label"><span class="dlg-row__n">' + esc(name) + '</span><span class="yo-row__sub dlg-t-' + line[0] + '">' +
      esc(line[1]) + '</span></span>' + dot(line[0]) + ico('i-chevron-right', 'yo-row__chev') + '</button>';
  }

  function addRow(to, label) {
    return '<button type="button" class="yo-row dlg-add" data-you-go="' + to + '"><span class="dlg-add__i">' + ico('i-plus') +
      '</span><span class="yo-row__label">' + label + '</span></button>';
  }

  function moreRow(act, n) {
    return '<button type="button" class="yo-row dlg-more" data-act="' + act + '"><span class="yo-row__label">Show all ' + n +
      '</span>' + ico('i-chevron-down', 'yo-row__chev') + '</button>';
  }

  function group(heading, id, rows) {
    return '<h3 class="yo-group__head">' + heading + '</h3><div class="yo-group" data-group="' + id + '">' + rows + '</div>';
  }

  /* "S1 · E3, E4", and "S1 · E1 to E8" for a run of them. */
  function episodes(codes) {
    var seasons = [];
    var odd = codes.some(function (code) {
      var m = /^S(\d+)E(\d+)$/.exec(code);
      if (!m) return true;
      var season = seasons.filter(function (s) { return s.n === Number(m[1]); })[0];
      if (!season) seasons.push(season = { n: Number(m[1]), eps: [] });
      season.eps.push(Number(m[2]));
      return false;
    });
    if (odd) return codes.join(', ');
    return seasons.map(function (s) {
      var eps = s.eps.sort(function (a, b) { return a - b; });
      var run = eps.length > 2 && eps[eps.length - 1] - eps[0] === eps.length - 1;
      var named = eps.length > 4 ? 'E' + eps.slice(0, 2).join(', E') + ' and ' + (eps.length - 2) + ' more' : 'E' + eps.join(', E');
      return 'S' + s.n + ' · ' + (run ? 'E' + eps[0] + ' to E' + eps[eps.length - 1] : named);
    }).join(' and ');
  }

  function heldRow(held) {
    var tint = Array.prototype.reduce.call(held.title, function (sum, c) { return sum + c.charCodeAt(0); }, 0) % 6;
    var film = held.kind === 'movie';
    var what = film ? 'Film' : episodes(held.episodes || []);
    return '<a class="yo-row dlg-row dlg-held" href="/downloads"><span class="dlg-poster" data-noart data-tint="' + tint + '"' +
      (film ? '' : ' data-tv') + ' aria-hidden="true"></span><span class="yo-row__label"><span class="dlg-row__n">' + esc(held.title) + '</span>' +
      (what ? '<span class="yo-row__sub">' + esc(what) + '</span>' : '') + '<span class="yo-row__sub">' + esc(held.reason) + '</span></span>' +
      ico('i-chevron-right', 'yo-row__chev') + '</a>';
  }

  function indexerRows(data) {
    var rank = { bad: 0, care: 1, ok: 2, off: 3 };
    var list = data.indexers.map(function (i) { return { row: i, line: W.indexerLine(i, data) }; });
    list.sort(function (a, b) { return a.row.priority - b.row.priority || a.row.id - b.row.id; });
    var many = list.length > 8;
    // With many, those that need someone come first, so the fold cannot hide them.
    if (many) list.sort(function (a, b) { return rank[a.line[0]] - rank[b.line[0]]; });
    var shown = many && !allIndexers ? list.slice(0, SHOWN_INDEXERS) : list;
    return shown.map(function (x) {
      var name = String(x.row.name);
      var letter = '<span class="yo-row__ico dlg-letter" aria-hidden="true">' + esc(Array.from(name)[0] || '?').toUpperCase() + '</span>';
      return row(BASE + '/indexer-' + Number(x.row.id), letter, name, x.line, !x.row.enabled);
    }).join('') + (shown.length < list.length ? moreRow('more-idx', list.length) : '') +
      addRow(BASE + '/indexer-new', 'Add an indexer');
  }

  function groupsHtml(data) {
    var held = data.held || [];
    var shown = allHeld ? held : held.slice(0, SHOWN_HELD);
    var client = data.nzbget;
    var glyph = '<span class="yo-row__ico glyph gy-nzbget" aria-hidden="true"><svg class="logo" focusable="false"><use href="#logo-nzbget"/></svg></span>';
    var order = ['movie', 'tv', 'anime'];
    var libraries = (data.libraries || []).slice().sort(function (a, b) { return order.indexOf(a.kind) - order.indexOf(b.kind); });
    return (held.length ? group('Waiting for a fix', 'held', shown.map(heldRow).join('') +
      (shown.length < held.length ? moreRow('more-held', held.length) : '')) : '') +
      group('Found on', 'find', indexerRows(data)) +
      group('Downloaded by', 'get', client ? row(BASE + '/nzbget', glyph, 'NZBGet', W.nzbgetLine(data), !client.enabled)
        : addRow(BASE + '/nzbget', 'Connect NZBGet')) +
      group('Filed into', 'file', libraries.map(function (library) {
        var icon = KIND_ICONS[library.kind] || KIND_ICONS.movie;
        var tile = '<span class="yo-row__ico yo-ico--' + icon[1] + '" aria-hidden="true">' + ico(icon[0]) + '</span>';
        return row(BASE + '/library-' + esc(library.kind), tile, W.KINDS[library.kind] || library.kind,
          W.libraryLine(library, data), false);
      }).join(''));
  }

  function block(v, inside) {
    return '<div class="setg-block dlg">' + D.head(v, 'Where new films and shows come from.') + inside + '</div>';
  }

  /* The card and the groups are filled in place, so each is changed without the other. */
  function shell(v) {
    return block(v, '<div class="dlg-now" data-now></div><div data-groups></div><p class="sr-only" role="status" data-say></p>');
  }

  /* A card as the read that did not ask NZBGet has it, its buttons held. Where nothing stands in
     the way, the ready card is laid out unseen under "Checking…". */
  function earlyCard(known, fixId) {
    var client = known.nzbget && known.nzbget.enabled ? known.nzbget : null;
    // As it will read once NZBGet has answered.
    var card = cardOf(client ? Object.assign({}, known, {
      nzbget: Object.assign({}, client, { answered_at: client.answered_at || known.now })
    }) : known);
    var head = card.key !== 'ready' ? card.head : headHtml(null, 'Checking…', []) +
      '<div class="dlg-hold"><p aria-hidden="true">' + esc(card.text) + '</p>' + (client ? '<p>Asking NZBGet.</p>' : '') + '</div>';
    if (card.fix && fixId) card.fix.id = fixId;
    var form = card.fix && D.fix(card.fix);
    if (form) {
      form.setAttribute('data-key', card.key);
      form.querySelector('.btn').setAttribute('aria-disabled', 'true');
      var field = form.querySelector('.inp');
      // The markup carries the attribute alone, not what was set on the field.
      var value = typedFor(card.key) ? typed.value : field.value;
      if (value) field.setAttribute('value', value);
    }
    return cardHtml(false, routeHtml('wait'), head, form ? form.outerHTML : '',
      actsHtml(card.acts, true), card.rows || '');
  }

  /* The card that is to follow, drawn from what is known, so that nothing under it moves as the
     answer comes. What NZBGet was last heard to fail at may have passed: none of it is shown
     until it answers. */
  function knownCard(known) {
    var client = known.nzbget && known.nzbget.enabled;
    var all = problems(known);
    var sure = client ? all.filter(function (p) { return !(p.about === 'nzbget' && p.level === 'stop'); }) : all;
    if (sure.length === all.length) return earlyCard(known);
    var stands = sure.some(function (p) { return p.level !== 'wait'; });
    var shown = earlyCard(Object.assign({}, known, {
      problems: sure, state: stands || known.state === 'trial' ? known.state : 'ready'
    }));
    // The card the old fault makes lies unseen in the same place, so that either answer has its room.
    return '<div class="dlg-stack"><div>' + shown + '</div><div class="dlg-stack__room" aria-hidden="true" inert>' +
      earlyCard(known, 'dlg-fix-room') + '</div></div>';
  }

  /* Until the first read: the card alone, or, once what is set up is known, the card over the
     groups. Groups drawn by guess would jump as the answer came. */
  function waiting(v) {
    if (D.known) {
      return block(v, '<div class="dlg-now" aria-busy="true">' + knownCard(D.known) + '</div>' +
        '<div data-groups>' + groupsHtml(D.known) + '</div>');
    }
    var mark = '<span class="skel dlg-mk"></span>';
    var line = '<span class="dlg-ln"></span>';
    var card = '<div class="dlg-now"><div class="dlg-now__in"><div class="dlg-now__top"><div class="dlg-route" aria-hidden="true">' +
      mark + line + mark + line + mark + '</div><div class="dlg-now__txt"><span class="skel skel--line dlg-sk-t"></span>' +
      '<span class="skel skel--line dlg-sk-p"></span></div></div><div class="dlg-acts"><span class="skel skel--pill dlg-sk-b"></span>' +
      '<span class="skel skel--pill dlg-sk-b dlg-sk-b2"></span></div></div></div>';
    return block(v, card + '<span class="sr-only" role="status">Loading</span>');
  }

  function paint(take) {
    if (!view || !D.data) return;
    D.run.adopt(D.data);
    paintCard(D.run.card() || cardOf(D.data), take);
    set(part('groups'), groupsHtml(D.data));
  }

  /* ── Presses ── */

  function words(title) { return { title: title, descText: WHY }; }

  function failed(err, fallback) {
    if (err && err.error === 'reauth_cancelled') return;
    window.UIFeedback.error(MM.api.messageOf(err, fallback || NO_ANSWER));
  }

  /* Writes, then has *what* checked where one is named, and draws what the page says now.
     `unchecked` is told of a write that went through with its check refused or lost. */
  function save(write, what, confirm, unchecked) {
    return D.act(function () {
      return write().then(function (got) {
        // Saved, whatever becomes of the check: the frame then reads the page again.
        return what ? MM.api.post(API + '/check', what).catch(function () {
          if (unchecked) unchecked();
          return got;
        }) : got;
      });
    }, confirm);
  }

  function put(url, body) {
    return function () { return MM.api.put(url, body); };
  }

  /* Why the check just answered did not get to *what*; '' where it did. */
  function missed(what) { return MM.settings.downloadingConnect.missed(D.data, what); }

  /* The card's field: resolves with why the value was not taken, or with nothing. */
  function send(p, form, value) {
    var client = D.data.nzbget || {};
    var indexerUrl = '/api/engine/indexers/' + p.id;
    var clientUrl = '/api/engine/clients/' + client.id;
    var write;
    var what = p.about === 'indexer' ? { what: 'indexer', id: p.id } : { what: 'nzbget' };
    if (form.save === 'indexer_key') {
      write = put(indexerUrl, { api_key: value });
    } else if (form.save === 'indexer_url') {
      var pasted = D.fix.split(value, p.what === 'path');
      var body = { base_url: pasted ? pasted.base_url : value };
      if (pasted && (pasted.api_path || p.what === 'path')) body.api_path = pasted.api_path || '/api';
      if (pasted && pasted.api_key) body.api_key = pasted.api_key;
      write = put(indexerUrl, body);
    } else if (form.save === 'nzbget_url') {
      write = put(clientUrl, { url: value });
    } else if (form.save === 'nzbget_password') {
      write = put(clientUrl, { password: value });
    } else {
      write = function () {
        return MM.api.post('/api/engine/path-mappings', { client_id: client.id, remote_prefix: p.path, local_prefix: value });
      };
    }
    said = null;
    var unchecked = false;
    return save(write, what, form.confirm, function () { unchecked = true; }).then(function () {
      var data = D.data;
      var why = missed(what);
      if (why) why = 'Saved, but not checked. ' + why;
      else if (unchecked) why = 'Saved, but it couldn’t be checked just now. Try again in a minute.';
      var still = problems(data).filter(function (q) {
        if (q.about !== p.about || q.id !== p.id || !D.asksFor(q, p.path)) return false;
        var now = W.problem(q, data).form;
        return !!now && now.field === form.field;
      })[0];
      paint();
      if (!still) {
        // With its field gone, a toast says it.
        if (why) window.UIFeedback.error(why);
        say(part('now').querySelector('.dlg-now__t').textContent);
        return '';
      }
      return why || W.problem(still, data).form.again;
    }, function (err) {
      if (err && err.error === 'not_a_folder') return 'mediaman can’t find that folder. Check the path, and that mediaman can open it.';
      if (err && err.status === 404) { D.removed(); return ''; }
      throw err;
    });
  }

  /* A press on a button of the card, until its answer is painted. */
  function working(act, label, what, request, confirm, done, note) {
    var lead = problems(D.data).filter(function (p) { return p.level !== 'wait'; })[0];
    var key = lead ? keyOf(lead) : null;
    var refusal = change.refused;
    busy = { act: act, label: label, check: what, note: note };
    said = null;
    paint();
    request(confirm).then(function () {
      busy = null;
      // The next step taken, the refusal shown before it has been read.
      if (change.refused === refusal) change.refused = null;
      var why = what ? missed(what) : '';
      if (why) window.UIFeedback.error('Not checked. ' + why);
      var stays = key && problems(D.data).some(function (p) { return keyOf(p) === key; });
      // What leads and was not asked has not failed to answer again.
      if (stays && !(what && missed({ what: lead.about, id: lead.id }))) tried[key] = true; else delete tried[key];
      if (done) done();
      paint();
      var title = part('now') && part('now').querySelector('.dlg-now__t');
      if (title) say(title.textContent);
    }, function (err) {
      busy = null;
      if (key && err && err.status >= 400 && err.data && err.data.message) said = { key: key, text: err.data.message };
      else failed(err);
      paint();
    });
  }

  function acting(request) {
    return function (confirm) { return D.act(request, confirm); };
  }

  /* Adds the categories of *kinds* to NZBGet or, with none named, switches its renaming off. */
  function changeNzbget(act, kinds) {
    var what = D.sub.change(kinds);
    change.refused = null;
    working(act, what.label, null, acting(function () {
      return what.send().catch(function (err) {
        if (!err || String(err.error).indexOf('nzbget_') !== 0) throw err;
        change.refused = { code: err.error, message: err.data.message, kinds: kinds };
        // Some are refused with the change saved: null has the page read again.
        return null;
      });
    }), words(what.title), null, what.note);
  }

  function check(arg, el) {
    var at = arg.split(':');
    var what = at[1] ? { what: at[0], id: Number(at[1]) } : { what: at[0] };
    // With nothing leading the card, the whole of it says it is checking, and no button spins.
    var leads = problems(D.data).some(function (p) { return p.level !== 'wait'; });
    working('check:' + arg, !leads ? '' : el.textContent === 'Try now' ? 'Trying…' : 'Checking…', what, acting(function () {
      return MM.api.post(API + '/check', what).catch(function (err) {
        // Removed meanwhile: the frame reads the page again, without it.
        if (err && err.status === 404) return null;
        throw err;
      });
    }), words('Check now?'), function () {
      if (what.what === 'all') checked = D.data;
    });
  }

  function aYearOn(row, today) {
    var from = row.expires_in < 0 ? today : row.expires_on;
    var rest = from.slice(4);
    return (Number(from.slice(0, 4)) + 1) + (rest === '-02-29' ? '-02-28' : rest);
  }

  function renew(id) {
    var row = indexer(id);
    if (!row) return;
    var url = '/api/engine/indexers/' + id;
    var was = row.expires_on;
    var next = aYearOn(row, D.data.today);
    working('renew:' + id, 'Saving…', null,
      function (confirm) { return save(put(url, { expires_on: next }), null, confirm); }, words('Save the date?'), function () {
        window.UIFeedback.toast('Paid until ' + W.date(next) + '.', {
          variant: 'success',
          action: {
            label: 'Undo',
            onClick: function () {
              // The pressed Undo has gone with its toast: the card's title takes the focus.
              save(put(url, { expires_on: was }), null, words('Save the date?')).then(function () { paint(true); }, failed);
            }
          }
        });
      });
  }

  function putAway() {
    var p = problems(D.data).filter(function (q) { return q.code === 'not_moved_over'; })[0];
    if (!p) return;
    window.UIFeedback.confirm({ title: 'Not everything came over', body: p.text, confirmLabel: 'Put it away' }).then(function (yes) {
      if (!yes) return;
      D.act(function () { return MM.api.post(API + '/put-away', { code: p.code }); }, words('Put it away?'))
        .then(function () { paint(true); }, failed);
    });
  }

  function showAll(id) {
    var el = view.body.querySelector('[data-group="' + id + '"]');
    var from = el.offsetHeight;
    var before = Array.prototype.indexOf.call(el.children, el.querySelector('.dlg-more'));
    paint();
    el = view.body.querySelector('[data-group="' + id + '"]');
    grow(el, from);
    // The row that was pressed is gone: the focus goes to the first one it brought.
    var next = el.children[before];
    if (next) next.focus({ preventScroll: true });
  }

  function press(el) {
    var all = el.getAttribute('data-act');
    var colon = all.indexOf(':');
    var verb = colon < 0 ? all : all.slice(0, colon);
    var arg = colon < 0 ? '' : all.slice(colon + 1);
    if (verb === 'more-idx') { allIndexers = true; showAll('find'); return; }
    if (verb === 'more-held') { allHeld = true; showAll('held'); return; }
    if (busy) return;
    if (verb === 'test') {
      D.run.open(D.data);
      var input = view.body.querySelector('#dlg-try-title');
      if (input) { input.focus({ preventScroll: true }); if (input.select) input.select(); }
    } else if (verb === 'test-close') {
      D.run.close();
      paint(true);
    } else if (verb === 'check') {
      check(arg, el);
    } else if (verb === 'switch-nzb') {
      working(all, 'Switching on…', null, function (confirm) {
        return save(put('/api/engine/clients/' + D.data.nzbget.id, { enabled: true }), null, confirm);
      }, words('Switch NZBGet on?'));
    } else if (verb === 'switch-idx') {
      var row = indexer(Number(arg));
      if (!row) return;
      var body = { enabled: true };
      if (!row.search_enabled && !row.rss_enabled) body.search_enabled = body.rss_enabled = true;
      working(all, 'Switching on…', null, function (confirm) {
        return save(put('/api/engine/indexers/' + row.id, body), null, confirm);
      }, words('Switch it on?'));
    } else if (verb === 'resume') {
      working(all, 'Resuming…', null, acting(function () { return MM.api.post(API + '/resume', {}); }), words('Resume NZBGet?'));
    } else if (verb === 'cats') {
      changeNzbget(all, arg.split(','));
    } else if (verb === 'stop-renaming') {
      changeNzbget(all, null);
    } else if (verb === 'renew') {
      renew(Number(arg));
    } else if (verb === 'date') {
      D.open(BASE + '/indexer-' + Number(arg), { focus: 'expires_on' });
    } else if (verb === 'put-away') {
      putAway();
    }
  }

  /* ── The view ── */

  D.register('home', {
    waiting: waiting,
    draw: function (v) {
      var waited = !!v.body.querySelector('[aria-busy]');
      var held = waited ? v.body.querySelector('.dlg-now').offsetHeight : 0;
      // The focus and the caret in the early card's field, for the same field of the card drawn now.
      var early = waited && v.body.querySelector('.dlg-fix');
      var on = early && early.contains(document.activeElement) ? document.activeElement : null;
      view = v;
      D.run.changed = function () { paint(); };
      v.body.innerHTML = shell(v);
      // Groups already on show do not fade in again.
      if (waited) (D.known ? ['now'] : ['now', 'groups']).forEach(function (name) { part(name).classList.add('fade-in'); });
      v.body.addEventListener('click', function (e) {
        var el = e.target.closest('[data-act]');
        if (el && el.getAttribute('aria-disabled') !== 'true') press(el);
      });
      paint(!!on);
      // A card drawn from what was known is never made shorter by the answer: nothing under it moves.
      if (waited && D.known) {
        part('now').style.minHeight = held + 'px';
        heldWidth = window.innerWidth;
      }
      if (held) grow(part('now'), held);
      if (on && part('now').getAttribute('data-key') === early.getAttribute('data-key')) {
        var again = part('now').querySelector('.dlg-fix .' + on.getAttribute('class').split(' ')[0]);
        again.focus({ preventScroll: true });
        if (typeof on.selectionStart === 'number') {
          // A caret in an empty field would stand before what has filled it since.
          var end = again.value.length;
          again.setSelectionRange(on.value ? on.selectionStart : end, on.value ? on.selectionEnd : end);
        }
      }
    },
    redraw: function () { paint(); }
  });

  /* The early card's field has nothing to send to yet: what is typed is kept for the field drawn
     after it, and a press does nothing, where the browser would load the page anew. */
  function earlyForm(e) { return e.target.closest && e.target.closest('[aria-busy] .dlg-fix'); }

  document.addEventListener('input', function (e) {
    var form = earlyForm(e);
    if (form) typed = { key: form.getAttribute('data-key'), value: e.target.value };
  });
  document.addEventListener('submit', function (e) {
    if (earlyForm(e)) e.preventDefault();
  });

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'settings') return;
    // Seen to on another page, a refusal here would be out of date.
    if (d.view !== BASE) change.refused = null;
    else release();
    D.run.show(d.view === BASE, d.view !== BASE && d.view.indexOf(BASE + '/') !== 0);
  });
  document.addEventListener('mm:you-hidden', function (e) {
    if (e.detail && e.detail.group === 'settings') D.run.show(false, true);
  });
  // A phone's address bar changes the height alone, as the page under the thumb is scrolled.
  window.addEventListener('resize', function () {
    if (window.innerWidth !== heldWidth) release();
  });
})();
