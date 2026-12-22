/**
 * settings/engine_clients.js — the Download clients section: the NZBGet the engine sends
 * releases to, its category for each kind of library and its priorities. Test checks it in
 * plain words, a line each: fine, a problem, or slower (imports will be copied, not moved).
 *
 * The list, its forms and its Test are those of settings/engine_indexers.js, which loads first.
 *
 * Cross-module dependencies:
 *   MM.settings.engineRecords, MM.dom
 */
(function () {
  'use strict';

  var records = window.MM && MM.settings && MM.settings.engineRecords;
  if (!records) return;
  var read = records.read;

  // NZBGet's own names for its priorities.
  var PRIORITIES = [
    { value: -100, label: 'Very low' },
    { value: -50, label: 'Low' },
    { value: 0, label: 'Normal' },
    { value: 50, label: 'High' },
    { value: 100, label: 'Very high' },
  ];

  // The field, its label, and the category releases go to while the field is empty.
  var KINDS = [
    ['category_movie', 'Movies', 'mm-movies'],
    ['category_tv', 'TV', 'mm-tv'],
    ['category_anime', 'Anime', 'mm-anime'],
  ];

  function clientState(c) {
    return c.enabled ? records.state('ok', 'On') : records.state('off', 'Turned off');
  }

  function clientSub(c) {
    // A server with no anime has nothing to say of its category.
    var cats = KINDS.filter(function (k) { return c[k[0]] || k[0] !== 'category_anime'; })
      .map(function (k) { return k[1] + ': ' + (c[k[0]] || k[2]); });
    return [records.host(c.url)].concat(cats).join(' · ');
  }

  // NZBGet's logo, from settings/_logos.html.
  function tile() {
    var span = MM.dom.el('span', 'glyph gy-nzbget eng-glyph', null, { 'aria-hidden': 'true' });
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'logo');
    svg.setAttribute('focusable', 'false');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#logo-nzbget');
    svg.appendChild(use);
    span.appendChild(svg);
    return span;
  }

  function category(kind) {
    return {
      name: kind[0],
      label: kind[1] + ' category',
      placeholder: kind[2],
      read: read.text(''),
    };
  }

  records.start({
    url: '/api/engine/clients',
    view: 'settings/clients',
    listId: 'client-list',
    addId: 'btn-add-client',
    foldId: 'client-add-fold',
    many: 'clients',
    one: 'client',
    plural: 'download clients',
    addTitle: 'Add NZBGet',
    addVerb: 'Add NZBGet',
    addFields: { kind: 'nzbget' },
    removeVerb: 'Remove NZBGet',
    emptyTitle: 'No download client yet',
    emptyText: 'Add the NZBGet the engine should send releases to.',
    tile: tile,
    state: clientState,
    sub: clientSub,
    removeWords: function (c) {
      return 'Remove ' + c.name + '? The engine stops sending downloads to it, and its saved password is deleted.';
    },
    result: function (got) { return got.results || []; },
    rows: [
      [
        { name: 'name', label: 'Name', initial: 'NZBGet', placeholder: 'NZBGet', read: read.text('Give it a name.') },
        { name: 'url', label: 'URL', placeholder: 'http://nzbget.example:6789', inputmode: 'url',
          read: read.text('Type NZBGet’s address.') },
      ],
      [
        { name: 'username', label: 'Username', optional: true, placeholder: 'nzbget', read: read.text('') },
        { name: 'password', label: 'Password', optional: true, secret: true,
          placeholder: function (c) { return c && c.has_password ? '••••••••••••' : 'Password'; },
          sub: function (c) { return c && c.has_password ? 'Leave blank to keep the saved password.' : ''; },
          read: read.secret('') },
      ],
      KINDS.map(category),
      [
        { name: 'priority_user', label: 'Priority for requests', options: PRIORITIES, initial: 0,
          sub: 'What someone asked for.', read: read.chosen },
        { name: 'priority_auto', label: 'Priority for the rest', options: PRIORITIES, initial: 0,
          sub: 'Upgrades and what the engine finds on its own.', read: read.chosen },
      ],
    ],
    switches: [
      { name: 'enabled', label: 'Enabled', sub: 'Off keeps it saved but sends it nothing.' },
    ],
  });
})();
