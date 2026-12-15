/**
 * settings/general.js — General settings entry point and wiring.
 *
 * Parses the server-rendered bootstrap payload, exposes `collectSettings`
 * (the JSON body for PUT /api/settings), and calls each sibling module's
 * `init()` in dependency order. The bootstrap (`settings.js`) invokes
 * `MM.settings.general.init()` once the Settings markup is in the page.
 *
 * The heavy lifting lives in:
 *   - settings/savebar.js          — dirty tracking, save submit, reauth retry
 *   - settings/disk_thresholds.js  — Plex pills + per-library folder cards
 *   - settings/overview.js         — weekly email summary + storage figures
 *   - settings/toggles.js          — toggle switches, collapse, reveal
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *
 * Exposes:
 *   MM.settings.general.init()
 *   MM.settings.general.collectSettings(now, saved) — read by savebar
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var BOOT = {};
  // The values of the last save, by id.
  var SENT = {};

  function parseBootstrap() {
    try {
      var node = document.getElementById('setg-bootstrap');
      if (node && node.textContent) { return JSON.parse(node.textContent); }
    } catch (_err) { /* fall through to default */ }
    return {};
  }

  // `now` and `saved` are the save bar's snapshots: what is sent comes from them, as the
  // live values go on changing while a save is under way.
  function collectSettings(now, saved) {
    if (now) SENT = now.values;
    function v(id) {
      if (now && id in now.values) return now.values[id];
      var el = document.getElementById(id);
      return el ? el.value : '';
    }
    // A whole number goes as one; anything else as typed, for the server to refuse rather than to store cut down.
    function n(id) { var text = String(v(id)).trim(); return /^-?\d+$/.test(text) ? parseInt(text, 10) : text; }
    var selectedLibs = now && now.disk ? now.disk.libs : [];
    var diskMap = now && now.disk ? MM.settings.diskThresholds.changes(saved.disk.disk, now.disk.disk) : null;
    var payload = {
      plex_url:              v('plex_url'),
      plex_token:            v('plex_token'),
      plex_libraries:        selectedLibs,
      sonarr_url:            v('sonarr_url'),
      sonarr_public_url:     v('sonarr_public_url'),
      sonarr_api_key:        v('sonarr_api_key'),
      radarr_url:            v('radarr_url'),
      radarr_public_url:     v('radarr_public_url'),
      radarr_api_key:        v('radarr_api_key'),
      nzbget_url:            v('nzbget_url'),
      nzbget_username:       v('nzbget_username'),
      nzbget_password:       v('nzbget_password'),
      docker_proxy_url:      v('docker_proxy_url'),
      mailgun_domain:        v('mailgun_domain'),
      mailgun_from_address:  v('mailgun_from_address'),
      mailgun_api_key:       v('mailgun_api_key'),
      mail_provider:         v('mail_provider'),
      ses_region:            v('ses_region'),
      ses_access_key_id:     v('ses_access_key_id'),
      ses_secret_access_key: v('ses_secret_access_key'),
      ses_from_address:      v('ses_from_address'),
      smtp_host:             v('smtp_host'),
      smtp_port:             v('smtp_port'),
      smtp_security:         v('smtp_security'),
      smtp_username:         v('smtp_username'),
      smtp_password:         v('smtp_password'),
      smtp_from_address:     v('smtp_from_address'),
      ai_provider:           v('ai_provider'),
      openai_api_key:        v('openai_api_key'),
      openai_model:          v('openai_model'),
      openai_search_model:   v('openai_search_model'),
      ai_picks_effort:       v('ai_picks_effort'),
      ai_search_effort:      v('ai_search_effort'),
      anthropic_api_key:     v('anthropic_api_key'),
      anthropic_model:       v('anthropic_model'),
      anthropic_search_model: v('anthropic_search_model'),
      anthropic_picks_effort: v('anthropic_picks_effort'),
      anthropic_search_effort: v('anthropic_search_effort'),
      openai_web_search_enabled: v('openai_web_search_enabled'),
      // As text: an emptied field is refused, where a 0 would switch the AI off.
      ai_questions_per_day:  v('ai_questions_per_day'),
      ai_everyone_per_day:   v('ai_everyone_per_day'),
      ai_monthly_budget:     v('ai_monthly_budget'),
      ai_picks_per_person:   v('ai_picks_per_person'),
      ai_people_per_scan:    v('ai_people_per_scan'),
      ai_refresh_every_days: v('ai_refresh_every_days'),
      ai_refreshes_per_day:  v('ai_refreshes_per_day'),
      ai_picks_every_days:   v('ai_picks_every_days'),
      ai_history_titles:     v('ai_history_titles'),
      ai_answer_titles:      v('ai_answer_titles'),
      ai_phrases:            v('ai_phrases'),
      tmdb_read_token:       v('tmdb_read_token'),
      omdb_api_key:          v('omdb_api_key'),
      base_url:              v('base_url'),
      scan_day:              v('scan_day'),
      scan_time:             v('scan_time'),
      scan_timezone:         v('scan_timezone'),
      library_sync_interval: v('library_sync_interval'),
      eviction_mode:         v('eviction_mode'),
      keep_free_gb:          n('keep_free_gb'),
      daily_limit_gb:        n('daily_limit_gb'),
      daily_limit_on:        v('daily_limit_on'),
      evict_only_recoverable: v('evict_only_recoverable'),
      suggestions_enabled:   v('suggestions_enabled'),
      auto_abandon_enabled:  v('auto_abandon_enabled'),
      import_retry_enabled:  v('import_retry_enabled'),
      import_fix_folder:     v('import_fix_folder'),
      google_cast_enabled:   v('google_cast_enabled'),
      keep_signed_in:        v('keep_signed_in'),
    };
    if (diskMap !== null) payload.disk_thresholds = diskMap;
    return payload;
  }

  function refreshOverviewHero() {
    if (MM.settings.overview && MM.settings.overview.refreshOverviewHero) {
      MM.settings.overview.refreshOverviewHero(SENT);
    }
  }

  function init() {
    BOOT = parseBootstrap();

    // Order matters: overview reads boot, savebar reads collectSettings, the
    // toggles/disk_thresholds modules call into savebar.markDirty.
    if (MM.settings.overview)        MM.settings.overview.init({ boot: BOOT });
    if (MM.settings.diskThresholds)  MM.settings.diskThresholds.init({
      selectedLibs: BOOT.selected_libraries || [],
      diskThresholds: BOOT.disk_thresholds || {},
    });
    if (MM.settings.toggles)         MM.settings.toggles.init();
    if (MM.settings.savebar)         MM.settings.savebar.init({
      getPayload: collectSettings,
      refreshOverviewHero: refreshOverviewHero,
    });
  }

  MM.settings.general = {
    init: init,
    collectSettings: collectSettings,
  };
})();
