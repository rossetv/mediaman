/**
 * The TV app's person screen: a face from a title's cast, and their titles, the library's first.
 *
 * TV.screen.push('person', {id, name}): `name` is shown while the person is asked for.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var D = TV.detail;
  if (!TV.screen || !D) return;

  var BIG_LINE = 120;   // taller than one line of an 84 px name (94 px), short of two (181)

  function draw(el, args) {
    var s = { el: el, args: args || {}, gone: false };
    el.mmPerson = s;
    open(s);
  }

  function open(s) {
    s.el.textContent = '';
    s.el.appendChild(D.node('div', 'tvt-art is-calm'));
    s.page = new D.Page(s.el);
    // Moved no further than this to fit a row, the head is still all under the top bar and is read.
    s.page.slack = 56;
    var head = top(s, s.args.name, null);
    head.className += ' is-wait';
    head.appendChild(D.node('div', 'tvt-bone'));
    TV.api.get('app/person/' + encodeURIComponent(String(s.args.id || '')), function (status, got) {
      if (s.gone) return;
      if (status === 200 && got.ok !== false && got.person) { fill(s, got); return; }
      s.page.node.textContent = '';
      var box = top(s, s.args.name, null);
      var why = status === 200 && got.tmdb_configured === false ? 'People cannot be looked up: the film database is not set up.'
        : D.trouble(status, { gone: 'Nothing is known of this person.', other: 'This person couldn’t be opened.' }, got && got.error);
      D.failed(box, why, function () { open(s); });
    });
  }

  /* The photo and the name, as the head of the page. */
  function top(s, name, photo) {
    var head = s.page.node.appendChild(D.node('div', 'tvt-who'));
    var pic = head.appendChild(D.node('span', 'tvt-face'));
    pic.appendChild(D.node('span', 'tvt-ph', window.MMTV.initials(name, 2)));
    if (D.usable(photo)) D.show(pic, photo);
    var words = head.appendChild(D.node('div', 'tvt-words'));
    var big = String(name || '').length <= 28, named = words.appendChild(D.node('h1', big ? 'tvt-name' : 'tvt-name is-long', name || ''));
    // Wide letters wrap sooner; read before the first paint, so the name never shows at the big size.
    if (big && (named.offsetHeight || 0) > BIG_LINE) named.className = 'tvt-name is-long';
    return words;
  }

  function lifeOf(p) {
    var born = p.birthday ? p.birthday.slice(0, 4) : '';
    if (p.deathday) return born ? born + ' – ' + p.deathday.slice(0, 4) : '';
    return born ? 'Born ' + born + (p.age ? ' (' + p.age + ')' : '') : '';
  }

  /* In Plex, or downloaded and not yet in Plex: the same as the server counts as held. */
  function isHeld(item) {
    return Boolean(item.in_library) || item.download_state === 'in_library' || item.download_state === 'partial';
  }

  function fill(s, got) {
    var p = got.person, items = got.items || [];
    s.page.node.textContent = '';
    var words = top(s, p.name || s.args.name, p.photo || p.photo_url || p.profile_url);
    var count = got.total > items.length ? 'Showing ' + items.length + ' of ' + D.plural(got.total, 'title', 'titles')
      : got.total ? D.plural(got.total, 'title', 'titles') : '';
    var kick = [p.job, count];
    words.insertBefore(D.node('div', 'tvt-kick', kick[0] && kick[1] ? kick.join(' · ') : kick[0] || kick[1]), words.firstChild);
    var life = lifeOf(p);
    if (life) words.appendChild(D.node('p', 'tvt-meta', life));
    if (p.biography) words.appendChild(D.node('p', 'tvt-ov', p.biography));

    var held = [], other = [];
    for (var i = 0; i < items.length; i++) (isHeld(items[i]) ? held : other).push(items[i]);
    var low = s.page.node.appendChild(D.node('div', 'tvt-low'));
    row(s, low, 'In your library', held);
    row(s, low, held.length ? 'Not in your library' : 'Their titles', other);
    if (!items.length) low.appendChild(D.node('p', 'tvt-wait', 'No titles to show for them.'));

    if (D.unplaced() && TV.screen.top() === 'person') {
      var first = s.el.querySelector('[data-f]');
      if (first) TV.focus.to(first);
    }
    TV.screen.ready(s.el);
  }

  function row(s, low, heading, items) {
    if (!items.length) return;
    var made = D.strip(s.page, low, heading, '');
    for (var i = 0; i < items.length; i++) D.titleCard(made.track, items[i], items[i].year || '');
    D.ready(made.track, 0);
  }

  TV.screen.add('person', {
    draw: draw,
    leave: function (el) { el.mmPerson.gone = true; },
  });
})();
