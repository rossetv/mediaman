/**
 * core/quality-words.js — what rules are called by the quality they get: one word for them, as
 * Settings and a title's page both say it. *rules* are {min_quality, cutoff_quality, max_quality,
 * upgrades_allowed}, by the server's names.
 *
 *   MM.quality.name(quality)    the plain words for one of the server's qualities
 *   MM.quality.group(quality)   its size: SD, 720p, 1080p or 4K
 *   MM.quality.picks            the four quick choices, each rules with an id and a name
 *   MM.quality.pickOf(rules)    the quick choice the rules are, or null
 *   MM.quality.word(rules)      "Full HD", else its sizes: "720p to 4K"
 */
(function () {
  'use strict';

  window.MM = window.MM || {};

  var CINEMA = ['Filmed in a cinema', 'SD'];
  var NAMES = {
    'WORKPRINT': CINEMA, 'CAM': CINEMA, 'TELESYNC': CINEMA, 'TELECINE': CINEMA, 'REGIONAL': CINEMA, 'DVDSCR': CINEMA,
    'SDTV': ['SD TV recording', 'SD'],
    'WEBRip-480p': ['480p streaming', 'SD'], 'WEBDL-480p': ['480p streaming', 'SD'],
    'DVD': ['DVD', 'SD'],
    'DVD-R': ['DVD, untouched', 'SD'],
    'Bluray-480p': ['480p Blu-ray', 'SD'],
    'Bluray-576p': ['576p Blu-ray', 'SD'],
    'HDTV-720p': ['720p TV recording', '720p'],
    'WEBRip-720p': ['720p streaming', '720p'], 'WEBDL-720p': ['720p streaming', '720p'],
    'Bluray-720p': ['720p Blu-ray', '720p'],
    'HDTV-1080p': ['1080p TV recording', '1080p'],
    'WEBRip-1080p': ['1080p streaming', '1080p'], 'WEBDL-1080p': ['1080p streaming', '1080p'],
    'Bluray-1080p': ['1080p Blu-ray', '1080p'],
    'Remux-1080p': ['1080p untouched', '1080p'],
    'HDTV-2160p': ['4K TV recording', '4K'],
    'WEBRip-2160p': ['4K streaming', '4K'], 'WEBDL-2160p': ['4K streaming', '4K'],
    'Bluray-2160p': ['4K Blu-ray', '4K'],
    'Remux-2160p': ['4K untouched', '4K']
  };

  function choice(id, name, min, stop, max) {
    return { id: id, name: name, min_quality: min, cutoff_quality: stop, max_quality: max };
  }

  var PICKS = [
    choice('small', 'Small', 'DVD', 'WEBDL-720p', 'Bluray-720p'),
    choice('hd', 'Full HD', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p'),
    choice('uhd', '4K', 'WEBDL-1080p', 'Bluray-2160p', 'Bluray-2160p'),
    choice('best', 'Best', 'Bluray-1080p', 'Remux-2160p', 'Remux-2160p')
  ];

  function name(quality) { return (NAMES[quality] || [quality])[0]; }
  function group(quality) { return (NAMES[quality] || [quality, '1080p'])[1]; }

  function pickOf(rules) {
    function same(pick, field) { return name(pick[field]) === name(rules[field]); }
    return PICKS.filter(function (p) {
      return same(p, 'min_quality') && same(p, 'max_quality') && (!rules.upgrades_allowed || same(p, 'cutoff_quality'));
    })[0] || null;
  }

  function word(rules) {
    var chosen = pickOf(rules);
    if (chosen) return chosen.name;
    var low = group(rules.min_quality);
    var high = group(rules.max_quality);
    return low === high ? low : low + ' to ' + high;
  }

  window.MM.quality = { name: name, group: group, picks: PICKS, pickOf: pickOf, word: word };
})();
