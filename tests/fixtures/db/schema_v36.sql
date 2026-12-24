-- The schema of a database at version 36, its tables grown column by column over many versions.
CREATE TABLE "admin_sessions" (
                        token TEXT PRIMARY KEY,
                        username TEXT NOT NULL REFERENCES admin_users(username)
                            ON DELETE CASCADE,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        token_hash TEXT,
                        last_used_at TEXT,
                        fingerprint TEXT,
                        issued_ip TEXT
                    , device_label TEXT, public_id TEXT, remembered INTEGER NOT NULL DEFAULT 0, lax_cookie INTEGER NOT NULL DEFAULT 0, email_prompt_done INTEGER NOT NULL DEFAULT 0);
CREATE TABLE admin_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
, must_change_password INTEGER NOT NULL DEFAULT 0, email TEXT, role TEXT NOT NULL DEFAULT 'admin', ai_history INTEGER NOT NULL DEFAULT 1, ai_auto_ask INTEGER NOT NULL DEFAULT 1, audio_lang TEXT, subtitle_lang TEXT, tv_auto_skip INTEGER NOT NULL DEFAULT 1, reduce_loud INTEGER NOT NULL DEFAULT 0, search_tonight INTEGER NOT NULL DEFAULT 1, notify_weekly INTEGER, notify_ready INTEGER NOT NULL DEFAULT 1, notify_updates INTEGER NOT NULL DEFAULT 1, pending_email TEXT, pending_email_at TEXT, pending_email_nonce TEXT, last_active_at TEXT, taste_invite_seen_at TEXT, taste_invite_later_until TEXT);
CREATE TABLE ai_budget_mails (
    month TEXT NOT NULL,
    level TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    tries INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (month, level)
);
CREATE TABLE ai_budget_seen (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    level TEXT NOT NULL,
    PRIMARY KEY (user_id, month, level)
);
CREATE TABLE ai_usage (
    month TEXT NOT NULL,
    provider TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (month, provider)
);
CREATE TABLE arr_id_map (
    service TEXT NOT NULL CHECK (service IN ('sonarr', 'radarr')),
    arr_kind TEXT NOT NULL
        CHECK (arr_kind IN ('series', 'episode', 'movie', 'episodefile', 'moviefile')),
    arr_id INTEGER NOT NULL,
    engine_id INTEGER NOT NULL,
    PRIMARY KEY (service, arr_kind, arr_id)
);
CREATE TABLE asks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    seasons TEXT NOT NULL,
    asked_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    space_reclaimed_bytes INTEGER,
    created_at TEXT NOT NULL
, actor TEXT, actor_id INTEGER);
CREATE TABLE cancelled_requests (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    cancelled_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id)
);
CREATE TABLE cast_tickets (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    session_hash TEXT NOT NULL,
    session_ends REAL,
    expires_at REAL NOT NULL,
    rating_key TEXT NOT NULL,
    quality TEXT NOT NULL,
    audio TEXT,
    subtitle TEXT,
    boot TEXT NOT NULL,
    stream_id TEXT
);
CREATE TABLE copy_checks (
    media_item_id TEXT PRIMARY KEY,
    checked_at TEXT,
    found INTEGER NOT NULL DEFAULT 0,
    reason TEXT
);
CREATE TABLE delete_intents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    media_item_id TEXT NOT NULL,
                    target_kind TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    last_error TEXT
                , confirmed_at TEXT, files TEXT);
CREATE TABLE deleted_media (
    audit_id INTEGER PRIMARY KEY,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    season_number INTEGER,
    title TEXT NOT NULL
);
CREATE TABLE download_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                title TEXT NOT NULL,
                media_type TEXT NOT NULL,
                tmdb_id INTEGER,
                service TEXT NOT NULL,
                notified INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            , tvdb_id INTEGER, claimed_at TEXT, season_number INTEGER, username TEXT, looking_sent_at TEXT, gave_up_at TEXT, gave_up_seasons TEXT, gave_up_sent_at TEXT, unread_ask TEXT, ready_sent_at TEXT);
CREATE TABLE engine_blocklist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
    title_id INTEGER NOT NULL,
    release_title TEXT NOT NULL,
    guid TEXT,
    indexer_id INTEGER REFERENCES engine_indexers(id) ON DELETE SET NULL,
    published_at TEXT,
    size_bytes INTEGER,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE engine_download_clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    username TEXT,
    password TEXT,
    category_movie TEXT,
    category_tv TEXT,
    category_anime TEXT,
    priority_user INTEGER NOT NULL DEFAULT 0,
    priority_auto INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
        CHECK (enabled IN (0, 1))
);
CREATE TABLE engine_episode_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL REFERENCES engine_series(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    quality_source TEXT,
    quality_resolution INTEGER,
    quality_modifier TEXT,
    quality_name TEXT,
    revision_version INTEGER NOT NULL DEFAULT 1,
    revision_real INTEGER NOT NULL DEFAULT 0
        CHECK (revision_real IN (0, 1)),
    quality_known INTEGER NOT NULL DEFAULT 1
        CHECK (quality_known IN (0, 1)),
    dolby_vision INTEGER NOT NULL DEFAULT 0
        CHECK (dolby_vision IN (0, 1)),
    hdr INTEGER NOT NULL DEFAULT 0
        CHECK (hdr IN (0, 1)),
    -- JSON list of language codes.
    languages TEXT NOT NULL DEFAULT '[]',
    release_group TEXT,
    release_title TEXT,
    added_at TEXT NOT NULL,
    imported_from_grab_id INTEGER REFERENCES engine_grabs(id) ON DELETE SET NULL
, other_show TEXT, other_show_state TEXT, length_seconds REAL, upgrades_stopped INTEGER NOT NULL DEFAULT 0, other_show_why TEXT, length_stamp TEXT);
CREATE TABLE engine_episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL REFERENCES engine_series(id) ON DELETE CASCADE,
    season_number INTEGER NOT NULL,
    episode_number INTEGER NOT NULL,
    absolute_number INTEGER,
    scene_season INTEGER,
    scene_episode INTEGER,
    scene_absolute INTEGER,
    tmdb_episode_id INTEGER,
    tvdb_episode_id INTEGER,
    title TEXT,
    -- An ISO 8601 time in UTC, or a bare date when the source gives no time of day.
    air_date_utc TEXT,
    -- This episode's length in minutes when the source gives one, else the series' applies.
    runtime_minutes INTEGER CHECK (runtime_minutes > 0),
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    file_id INTEGER REFERENCES engine_episode_files(id) ON DELETE SET NULL,
    gone_from_source_at TEXT,
    -- 1 when a refresh could not place this episode and a person should look.
    numbering_review INTEGER NOT NULL DEFAULT 0
        CHECK (numbering_review IN (0, 1)),
    -- 1 when a refresh set numbering_review, so a later refresh may clear it.
    review_set_by_refresh INTEGER NOT NULL DEFAULT 0
        CHECK (review_set_by_refresh IN (0, 1)),
    -- Why a refresh flagged numbering_review, for the person who settles it.
    review_reason TEXT,
    -- The last cross-check of the sources: 1 disputed, 0 agreed, NULL never checked.
    source_disputed INTEGER
        CHECK (source_disputed IN (0, 1)),
    -- Where the source numbered this episode at the last refresh; NULL until then.
    source_season INTEGER,
    source_episode INTEGER,
    -- 1 when a person accepted the episode's numbering; a refresh does not flag it again
    -- until its number, or the source's number for it, changes. With gone_from_source_at
    -- set, a person kept an episode the source no longer lists.
    numbering_settled INTEGER NOT NULL DEFAULT 0
        CHECK (numbering_settled IN (0, 1))
, aired_on TEXT);
CREATE TABLE engine_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            kind TEXT NOT NULL,
            ref TEXT NOT NULL,
            grab_id INTEGER,
            title_kind TEXT NOT NULL CHECK (title_kind IN ('movie', 'tv')),
            tmdb_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            episodes TEXT NOT NULL DEFAULT '[]',
            release_name TEXT NOT NULL DEFAULT '',
            quality TEXT NOT NULL DEFAULT '',
            replaced INTEGER NOT NULL DEFAULT 0 CHECK (replaced IN (0, 1)),
            retrying INTEGER NOT NULL DEFAULT 0 CHECK (retrying IN (0, 1)),
            reason TEXT NOT NULL DEFAULT ''
        );
CREATE TABLE engine_grab_items (
    grab_id INTEGER NOT NULL REFERENCES engine_grabs(id) ON DELETE CASCADE,
    episode_id INTEGER REFERENCES engine_episodes(id) ON DELETE CASCADE,
    movie_id INTEGER REFERENCES engine_movies(id) ON DELETE CASCADE,
    active INTEGER NOT NULL DEFAULT 1
        CHECK (active IN (0, 1)),
    CHECK ((episode_id IS NULL) != (movie_id IS NULL))
);
CREATE TABLE engine_grabs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tracking_id TEXT NOT NULL UNIQUE,
    guid TEXT,
    indexer_id INTEGER REFERENCES engine_indexers(id) ON DELETE SET NULL,
    client_id INTEGER REFERENCES engine_download_clients(id) ON DELETE SET NULL,
    client_job_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
    title_id INTEGER NOT NULL,
    release_title TEXT NOT NULL,
    size_bytes INTEGER,
    quality_source TEXT,
    quality_resolution INTEGER,
    quality_modifier TEXT,
    quality_name TEXT,
    revision_version INTEGER NOT NULL DEFAULT 1,
    revision_real INTEGER NOT NULL DEFAULT 0
        CHECK (revision_real IN (0, 1)),
    origin TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    requested_by INTEGER REFERENCES admin_users(id) ON DELETE SET NULL,
    state TEXT NOT NULL DEFAULT 'sending',
    -- When the grab entered its current state, such as the start of a hold.
    state_since TEXT NOT NULL,
    -- 1 when the failure was ours, not the release's.
    our_fault INTEGER NOT NULL DEFAULT 0
        CHECK (our_fault IN (0, 1)),
    last_error TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
, asked INTEGER NOT NULL DEFAULT 0, picked INTEGER NOT NULL DEFAULT 0, in_doubt INTEGER NOT NULL DEFAULT 0, unsure INTEGER NOT NULL DEFAULT 0, kept_file TEXT, used INTEGER NOT NULL DEFAULT 0, doubted_since TEXT, ran TEXT);
CREATE TABLE engine_import_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grab_id INTEGER NOT NULL REFERENCES engine_grabs(id) ON DELETE CASCADE,
    source_path TEXT NOT NULL,
    temp_path TEXT,
    target_path TEXT,
    -- The file this import replaces; an episode or a movie file as the grab's kind says.
    old_file_id INTEGER,
    step TEXT NOT NULL DEFAULT 'planned',
    error TEXT,
    updated_at TEXT NOT NULL
, size_bytes INTEGER);
CREATE TABLE engine_indexer_status (
    indexer_id INTEGER PRIMARY KEY REFERENCES engine_indexers(id) ON DELETE CASCADE,
    escalation_level INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    initial_failure TEXT,
    most_recent_failure TEXT,
    disabled_until TEXT,
    last_failure_reason TEXT,
    last_rss_at TEXT,
    last_search_at TEXT,
    count_day TEXT,
    query_count INTEGER NOT NULL DEFAULT 0,
    grab_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE engine_indexers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    api_path TEXT NOT NULL DEFAULT '/api',
    api_key TEXT NOT NULL,
    -- JSON list of category ids.
    categories TEXT NOT NULL DEFAULT '[]',
    priority INTEGER NOT NULL DEFAULT 25,
    rss_enabled INTEGER NOT NULL DEFAULT 1
        CHECK (rss_enabled IN (0, 1)),
    search_enabled INTEGER NOT NULL DEFAULT 1
        CHECK (search_enabled IN (0, 1)),
    daily_query_limit INTEGER,
    daily_grab_limit INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1
        CHECK (enabled IN (0, 1)),
    added_at TEXT NOT NULL
, expires_on TEXT, expiry_notice INTEGER, inside_address INTEGER);
CREATE TABLE engine_library_settings (
    plex_library_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv', 'anime')),
    profile_id INTEGER REFERENCES engine_quality_profiles(id) ON DELETE SET NULL,
    root_folder_id INTEGER REFERENCES engine_root_folders(id) ON DELETE SET NULL,
    series_type_default TEXT NOT NULL DEFAULT 'standard'
        CHECK (series_type_default IN ('standard', 'anime')),
    monitor_new TEXT NOT NULL DEFAULT 'all' CHECK (monitor_new IN ('all', 'future', 'none'))
);
CREATE TABLE engine_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE engine_movie_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    movie_id INTEGER NOT NULL REFERENCES engine_movies(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    quality_source TEXT,
    quality_resolution INTEGER,
    quality_modifier TEXT,
    quality_name TEXT,
    revision_version INTEGER NOT NULL DEFAULT 1,
    revision_real INTEGER NOT NULL DEFAULT 0
        CHECK (revision_real IN (0, 1)),
    quality_known INTEGER NOT NULL DEFAULT 1
        CHECK (quality_known IN (0, 1)),
    dolby_vision INTEGER NOT NULL DEFAULT 0
        CHECK (dolby_vision IN (0, 1)),
    hdr INTEGER NOT NULL DEFAULT 0
        CHECK (hdr IN (0, 1)),
    languages TEXT NOT NULL DEFAULT '[]',
    release_group TEXT,
    release_title TEXT,
    added_at TEXT NOT NULL,
    imported_from_grab_id INTEGER REFERENCES engine_grabs(id) ON DELETE SET NULL
, upgrades_stopped INTEGER NOT NULL DEFAULT 0, other_show TEXT, other_show_state TEXT, other_show_why TEXT);
CREATE TABLE engine_movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER NOT NULL UNIQUE,
    imdb_id TEXT,
    title TEXT NOT NULL,
    sort_title TEXT,
    year INTEGER,
    original_language TEXT,
    runtime_minutes INTEGER CHECK (runtime_minutes > 0),
    plex_library_id TEXT,
    root_folder_id INTEGER REFERENCES engine_root_folders(id) ON DELETE SET NULL,
    path TEXT,
    profile_id INTEGER REFERENCES engine_quality_profiles(id) ON DELETE SET NULL,
    profile_overrides TEXT,
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    evicted_at TEXT,
    evicted_by_audit_id INTEGER,
    file_id INTEGER REFERENCES engine_movie_files(id) ON DELETE SET NULL,
    added_at TEXT NOT NULL,
    added_by INTEGER REFERENCES admin_users(id) ON DELETE SET NULL,
    last_refreshed_at TEXT
, release_date TEXT, release_years TEXT);
CREATE TABLE engine_plex_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id TEXT NOT NULL,
    folder TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    sent_at TEXT,
    state TEXT NOT NULL DEFAULT 'planned'
);
CREATE TABLE engine_quality_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
    min_quality TEXT NOT NULL,
    cutoff_quality TEXT NOT NULL,
    max_quality TEXT NOT NULL,
    upgrades_allowed INTEGER NOT NULL DEFAULT 1
        CHECK (upgrades_allowed IN (0, 1)),
    upgrade_revisions INTEGER NOT NULL DEFAULT 1
        CHECK (upgrade_revisions IN (0, 1)),
    dolby_vision_allowed INTEGER NOT NULL DEFAULT 1
        CHECK (dolby_vision_allowed IN (0, 1)),
    preferred_language TEXT,
    prefer_original_language INTEGER NOT NULL DEFAULT 0
        CHECK (prefer_original_language IN (0, 1)),
    refuse_without_preferred INTEGER NOT NULL DEFAULT 0
        CHECK (refuse_without_preferred IN (0, 1)),
    -- JSON list of words that make a release unacceptable.
    refused_terms TEXT NOT NULL DEFAULT '[]',
    min_mb_per_min REAL,
    max_mb_per_min REAL
, for_titles INTEGER NOT NULL DEFAULT 0, page_made INTEGER NOT NULL DEFAULT 0);
CREATE TABLE engine_release_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    search_job_id INTEGER NOT NULL REFERENCES engine_search_jobs(id) ON DELETE CASCADE,
    guid TEXT NOT NULL,
    indexer_id INTEGER REFERENCES engine_indexers(id) ON DELETE SET NULL,
    release_title TEXT NOT NULL,
    size_bytes INTEGER,
    published_at TEXT,
    -- JSON of what parsing the release title gave.
    parsed TEXT,
    rank INTEGER,
    rejection TEXT,
    expires_at TEXT NOT NULL
);
CREATE TABLE engine_remote_path_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES engine_download_clients(id) ON DELETE CASCADE,
    remote_prefix TEXT NOT NULL,
    local_prefix TEXT NOT NULL
);
CREATE TABLE engine_root_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv', 'anime')),
    path TEXT NOT NULL UNIQUE,
    added_at TEXT NOT NULL
);
CREATE TABLE engine_search_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    title_id INTEGER NOT NULL,
    season_number INTEGER,
    reason TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    requested_by INTEGER REFERENCES admin_users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    outcome TEXT
);
CREATE TABLE engine_seasons (
    series_id INTEGER NOT NULL REFERENCES engine_series(id) ON DELETE CASCADE,
    season_number INTEGER NOT NULL,
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    evicted_at TEXT,
    evicted_by_audit_id INTEGER,
    PRIMARY KEY (series_id, season_number)
);
CREATE TABLE engine_series (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER NOT NULL UNIQUE,
    tvdb_id INTEGER,
    imdb_id TEXT,
    tvmaze_id INTEGER,
    title TEXT NOT NULL,
    sort_title TEXT,
    year INTEGER,
    original_language TEXT,
    status TEXT,
    -- Typical length of an episode in minutes, for per-minute size limits; NULL when unknown.
    runtime_minutes INTEGER CHECK (runtime_minutes > 0),
    series_type TEXT NOT NULL DEFAULT 'standard' CHECK (series_type IN ('standard', 'anime')),
    numbering_source TEXT NOT NULL DEFAULT 'tmdb',
    plex_library_id TEXT,
    root_folder_id INTEGER REFERENCES engine_root_folders(id) ON DELETE SET NULL,
    path TEXT,
    profile_id INTEGER REFERENCES engine_quality_profiles(id) ON DELETE SET NULL,
    -- JSON of per-title profile fields that differ from the profile.
    profile_overrides TEXT,
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    monitor_new TEXT NOT NULL DEFAULT 'all' CHECK (monitor_new IN ('all', 'future', 'none')),
    added_at TEXT NOT NULL,
    added_by INTEGER REFERENCES admin_users(id) ON DELETE SET NULL,
    last_refreshed_at TEXT
, evicted_whole INTEGER NOT NULL DEFAULT 0 CHECK (evicted_whole IN (0, 1)));
CREATE TABLE engine_shadow_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
            title_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            year INTEGER,
            tmdb_id INTEGER,
            tvdb_id INTEGER,
            season_number INTEGER,
            episodes TEXT NOT NULL DEFAULT '[]',
            release_title TEXT NOT NULL,
            guid TEXT NOT NULL,
            indexer_id INTEGER NOT NULL,
            indexer TEXT,
            quality TEXT NOT NULL,
            release_group TEXT,
            size_bytes INTEGER NOT NULL,
            reason TEXT NOT NULL,
            origin TEXT NOT NULL,
            first_decided_at TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            UNIQUE (kind, title_id, indexer_id, guid)
        );
CREATE TABLE engine_title_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('series', 'movie')),
    title_id INTEGER NOT NULL,
    alias TEXT NOT NULL,
    alias_normalised TEXT NOT NULL,
    season_number INTEGER,
    source TEXT NOT NULL
);
CREATE TABLE engine_wanted_attempts (
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
    title_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL DEFAULT -1,
    failures INTEGER NOT NULL DEFAULT 0,
    last_search_at TEXT,
    next_search_at TEXT,
    gave_up_at TEXT,
    reset_at TEXT,
    PRIMARY KEY (kind, title_id, season_number)
);
CREATE TABLE eviction_days (
    disk_key TEXT NOT NULL,
    day TEXT NOT NULL,
    evicted_bytes INTEGER NOT NULL DEFAULT 0,
    allowed_bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (disk_key, day)
);
CREATE TABLE eviction_facts (
    audit_id INTEGER PRIMARY KEY,
    disk_key TEXT,
    need_bytes INTEGER,
    free_before_bytes INTEGER,
    free_after_bytes INTEGER,
    for_title TEXT,
    keep_free_bytes INTEGER,
    evicted_title TEXT
);
CREATE TABLE eviction_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE eviction_notices (
    disk_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    detail TEXT,
    need_bytes INTEGER,
    for_title TEXT,
    updated_at TEXT,
    reclaimable_bytes INTEGER,
    held TEXT,
    free_bytes INTEGER
, for_key TEXT, next_bytes INTEGER);
CREATE TABLE keep_tokens_used (
                    token_hash TEXT PRIMARY KEY,
                    used_at TEXT NOT NULL
                );
CREATE TABLE kept_shows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                show_rating_key TEXT NOT NULL UNIQUE,
                show_title TEXT NOT NULL,
                action TEXT NOT NULL,
                execute_at TEXT,
                snooze_duration TEXT,
                created_at TEXT NOT NULL
            );
CREATE TABLE language_copies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    rating_key TEXT NOT NULL,
    season_key TEXT,
    scope TEXT NOT NULL CHECK (scope IN ('movie', 'episode', 'season')),
    language TEXT NOT NULL,
    service TEXT NOT NULL CHECK (service IN ('radarr', 'sonarr')),
    arr_id INTEGER NOT NULL,
    season_number INTEGER,
    episode_id INTEGER,
    parts TEXT NOT NULL DEFAULT '{}',
    lacked TEXT NOT NULL DEFAULT '[]',
    release_languages TEXT NOT NULL,
    quality TEXT NOT NULL,
    size_bytes INTEGER,
    asked_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'asked' CHECK (state IN ('asked', 'ready', 'lacks', 'gone')),
    done_at TEXT
);
CREATE TABLE login_failures (
                username TEXT PRIMARY KEY,
                failure_count INTEGER NOT NULL DEFAULT 0,
                first_failure_at TEXT,
                locked_until TEXT
            );
CREATE TABLE mcp_confirmations (
    code_hash TEXT PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    payload TEXT NOT NULL,
    digest TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE mcp_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    refresh_hash TEXT NOT NULL UNIQUE,
    prev_refresh_hash TEXT,
    rotated_at TEXT,
    -- The current refresh token, sealed under the previous one, so a retry inside the grace
    -- window gets the same pair back.
    grace_blob TEXT,
    refresh_expires TEXT NOT NULL,
    reauth_until TEXT,
    -- The resource the grant was issued for, if the client named one.
    resource TEXT
);
CREATE TABLE mcp_spent_refresh (
    token_hash TEXT PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE media_items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    show_title TEXT,
    season_number INTEGER,
    plex_library_id INTEGER NOT NULL,
    plex_rating_key TEXT NOT NULL,
    sonarr_id INTEGER,
    radarr_id INTEGER,
    added_at TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    poster_path TEXT,
    last_scanned_at TEXT
, last_watched_at TEXT, show_rating_key TEXT, tmdb_id INTEGER, tvdb_id INTEGER, tracked_files TEXT, episode_count INTEGER, episode_keys TEXT, year INTEGER, last_tmdb_id INTEGER, last_tvdb_id INTEGER, first_listed_at TEXT, unlisted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE newsletter_deliveries (
                    scheduled_action_id INTEGER NOT NULL,
                    recipient TEXT NOT NULL,
                    sent_at TEXT,
                    error TEXT,
                    attempted_at TEXT NOT NULL,
                    PRIMARY KEY (scheduled_action_id, recipient)
                );
CREATE TABLE oauth_access_tokens (
    token_hash TEXT PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE oauth_clients (
    client_id TEXT PRIMARY KEY,
    metadata TEXT NOT NULL,
    client_name TEXT,
    created_at TEXT NOT NULL,
    -- Set when a code was first exchanged for this client; unapproved clients are purged.
    approved_at TEXT,
    -- The latest code exchange or refresh; approved clients with no connection are purged a
    -- month after it.
    last_seen_at TEXT
);
CREATE TABLE oauth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    resource TEXT,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE pending_unmonitors (
    audit_id INTEGER PRIMARY KEY,
    radarr_id INTEGER,
    sonarr_id INTEGER,
    tracked_files TEXT,
    removed_files TEXT
);
CREATE TABLE played_titles (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    media_type TEXT NOT NULL,
    title TEXT NOT NULL,
    tmdb_id INTEGER,
    played_at TEXT NOT NULL,
    PRIMARY KEY (username, media_type, title)
);
CREATE TABLE plex_held_selections (
    rating_key TEXT PRIMARY KEY,
    part_id TEXT NOT NULL,
    audio_stream_id TEXT,
    subtitle_stream_id TEXT,
    held_at TEXT NOT NULL
);
CREATE TABLE plex_link_moves (
    username TEXT PRIMARY KEY REFERENCES admin_users(username) ON DELETE CASCADE,
    moved_at TEXT NOT NULL
);
CREATE TABLE plex_links (
    username TEXT PRIMARY KEY REFERENCES admin_users(username) ON DELETE CASCADE,
    plex_account_id INTEGER NOT NULL UNIQUE,
    server_account_id INTEGER NOT NULL UNIQUE,
    plex_name TEXT NOT NULL,
    server_id TEXT NOT NULL,
    linked_at TEXT NOT NULL,
    last_read_at TEXT,
    -- JSON list of the Plex libraries the plays held here cover.
    libraries TEXT,
    last_tried_at TEXT
);
CREATE TABLE plex_plays (
    username TEXT NOT NULL REFERENCES plex_links(username) ON DELETE CASCADE,
    history_key TEXT NOT NULL,
    media_type TEXT NOT NULL,
    title TEXT NOT NULL,
    show_title TEXT,
    show_rating_key TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    rating_key TEXT,
    viewed_at TEXT NOT NULL,
    library_id TEXT,
    PRIMARY KEY (username, history_key)
);
CREATE TABLE pruned_keeps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    action TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    execute_at TEXT,
    token_used INTEGER NOT NULL,
    snoozed_at TEXT,
    snooze_duration TEXT
, tmdb_id INTEGER, plex_library_id INTEGER, tvdb_id INTEGER, given_libraries TEXT, given_to TEXT, tracked_files TEXT);
CREATE TABLE pruned_progress (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    rating_key TEXT NOT NULL,
    media_item_id TEXT NOT NULL,
    show_rating_key TEXT,
    position_s REAL NOT NULL,
    duration_s REAL NOT NULL,
    watched INTEGER NOT NULL,
    credited_at TEXT,
    updated_at TEXT NOT NULL,
    seen_at TEXT,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    episode_path TEXT,
    episode_number INTEGER,
    pruned_at TEXT NOT NULL, tmdb_id INTEGER, tvdb_id INTEGER,
    PRIMARY KEY (username, rating_key)
);
CREATE TABLE pruned_show_seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    show_rating_key TEXT NOT NULL,
    media_item_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    season_number INTEGER
, tmdb_id INTEGER, tvdb_id INTEGER, plex_library_id INTEGER, given_libraries TEXT, given_to TEXT, tracked_files TEXT);
CREATE TABLE pruned_watches (
    media_item_id TEXT PRIMARY KEY,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    show_title TEXT,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    last_watched_at TEXT NOT NULL
, last_tmdb_id INTEGER, last_tvdb_id INTEGER, tracked_files TEXT);
CREATE TABLE ratings_cache (
                tmdb_id INTEGER NOT NULL,
                media_type TEXT NOT NULL,
                imdb_rating TEXT,
                rt_rating TEXT,
                metascore TEXT,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (tmdb_id, media_type)
            );
CREATE TABLE reauth_tickets (
                    session_token_hash TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    granted_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
CREATE TABLE recent_downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dl_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                media_type TEXT NOT NULL DEFAULT 'movie',
                poster_url TEXT DEFAULT '',
                completed_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
CREATE TABLE recommended_spotlights (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    shown_at TEXT NOT NULL,
    PRIMARY KEY (username, title_key)
);
CREATE TABLE recommended_visits (
    username TEXT PRIMARY KEY REFERENCES admin_users(username) ON DELETE CASCADE,
    visited_at TEXT NOT NULL,
    seen_at TEXT,
    previous_at TEXT,
    spotlight TEXT
);
CREATE TABLE refresh_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL DEFAULT 'running',
                    error TEXT
                , owner_id TEXT, heartbeat_at TEXT);
CREATE TABLE scan_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL DEFAULT 'running',
                    error TEXT
                , owner_id TEXT, heartbeat_at TEXT);
CREATE TABLE "scheduled_actions" (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        media_item_id TEXT NOT NULL REFERENCES media_items(id),
                        action TEXT NOT NULL,
                        scheduled_at TEXT NOT NULL,
                        execute_at TEXT,
                        token TEXT UNIQUE,
                        token_used INTEGER NOT NULL DEFAULT 0,
                        snoozed_at TEXT,
                        snooze_duration TEXT,
                        notified INTEGER NOT NULL DEFAULT 0,
                        is_reentry INTEGER NOT NULL DEFAULT 0,
                        delete_status TEXT NOT NULL DEFAULT 'pending',
                        token_hash TEXT
                    , removed_files TEXT);
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE show_move_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    move_id INTEGER NOT NULL REFERENCES show_moves(id) ON DELETE CASCADE,
    file_id INTEGER NOT NULL,
    step TEXT NOT NULL DEFAULT 'planned',
    back INTEGER NOT NULL DEFAULT 0,
    source_path TEXT NOT NULL,
    target_path TEXT,
    size_bytes INTEGER,
    from_episodes TEXT NOT NULL,
    to_episodes TEXT,
    shown_at TEXT NOT NULL,
    marks TEXT NOT NULL,
    reason TEXT,
    waiting TEXT,
    tries INTEGER NOT NULL DEFAULT 0,
    retry_at TEXT,
    doubted_since TEXT,
    UNIQUE (move_id, file_id)
);
CREATE TABLE show_moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL,
    -- NULL until the other show is in the library.
    other_id INTEGER,
    other_tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    other TEXT NOT NULL,
    state TEXT NOT NULL,
    back INTEGER NOT NULL DEFAULT 0,
    waiting TEXT,
    doubted_since TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                year INTEGER,
                media_type TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'personal',
                tmdb_id INTEGER,
                imdb_id TEXT,
                description TEXT,
                reason TEXT,
                poster_url TEXT,
                trailer_url TEXT,
                created_at TEXT NOT NULL
            , rating REAL, rt_rating TEXT, batch_id TEXT, downloaded_at TEXT, tagline TEXT, runtime INTEGER, genres TEXT, cast_json TEXT, director TEXT, trailer_key TEXT, imdb_rating TEXT, metascore TEXT, backdrop_url TEXT, adult_checked INTEGER);
CREATE TABLE taste_portrait_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE taste_portraits (
    user_id INTEGER PRIMARY KEY REFERENCES admin_users(id) ON DELETE CASCADE,
    portrait TEXT,
    summary TEXT,
    made_at TEXT,
    fingerprint TEXT,
    with_history INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    note_at TEXT,
    asked_at TEXT
, prev_shares TEXT, seen_made_at TEXT, made_by TEXT);
CREATE TABLE title_meta (
    id_type TEXT NOT NULL,
    id INTEGER NOT NULL,
    tmdb_id INTEGER,
    details TEXT,
    cast_json TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (id_type, id)
);
CREATE TABLE title_swap_links (
    link TEXT PRIMARY KEY,
    original TEXT NOT NULL,
    made_at TEXT NOT NULL,
    rating_key TEXT NOT NULL
);
CREATE TABLE title_swap_marks (
    rating_key TEXT PRIMARY KEY,
    old_size INTEGER,
    sent TEXT CHECK (sent IN ('grab', 'import', 'lost')),
    mark_pending INTEGER NOT NULL DEFAULT 0,
    sent_at TEXT
);
CREATE TABLE title_swaps (
    rating_key TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    name TEXT NOT NULL,
    media_id TEXT NOT NULL,
    section_id TEXT,
    service TEXT NOT NULL CHECK (service IN ('radarr', 'sonarr')),
    arr_id INTEGER NOT NULL,
    episode_id INTEGER,
    episode_ids TEXT NOT NULL DEFAULT '',
    height INTEGER,
    dolby_vision INTEGER NOT NULL DEFAULT 0,
    step TEXT NOT NULL CHECK (step IN ('looking', 'downloading', 'replacing', 'done',
        'waiting', 'retry', 'limit', 'not_in_arr')),
    reason TEXT,
    done_count INTEGER NOT NULL DEFAULT 0,
    grabbed TEXT NOT NULL DEFAULT '',
    release TEXT,
    download_id TEXT,
    grabbed_at TEXT,
    old_file_id INTEGER,
    old_path TEXT,
    safety_link TEXT,
    command_id INTEGER,
    pressed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE track_languages (
    code TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);
CREATE TABLE turned_down (
    kind TEXT NOT NULL,
    title_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    episode INTEGER NOT NULL,
    quality TEXT NOT NULL,
    release_title TEXT NOT NULL,
    size_bytes INTEGER,
    minutes REAL,
    dolby_vision INTEGER NOT NULL,
    languages TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (kind, title_id, season, episode, quality)
);
CREATE TABLE tv_people (
    tv_id INTEGER NOT NULL REFERENCES tvs(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    paired_at TEXT NOT NULL, quality TEXT,
    PRIMARY KEY (tv_id, user_id)
);
CREATE TABLE tvs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT UNIQUE,
    address TEXT,
    udn TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT, resume_play_id TEXT, resume_state TEXT, viewer_id INTEGER REFERENCES admin_users(id) ON DELETE SET NULL, viewer_gone INTEGER NOT NULL DEFAULT 0, hdr_surround INTEGER NOT NULL DEFAULT 1, adapt_quality TEXT, hevc_off_ua TEXT,
    CHECK ((kind = 'page' AND owner_id IS NOT NULL AND token_hash IS NOT NULL)
        OR (kind = 'older' AND owner_id IS NULL AND token_hash IS NULL AND address IS NOT NULL))
);
CREATE TABLE used_download_tokens (
                    token_hash TEXT PRIMARY KEY,
                    expires_at TEXT NOT NULL,
                    used_at TEXT NOT NULL
                );
CREATE TABLE user_ai_answers (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    query_key TEXT NOT NULL,
    answer TEXT NOT NULL,
    made_at TEXT NOT NULL,
    PRIMARY KEY (user_id, kind, query_key)
);
CREATE TABLE user_ai_phrases (
    user_id INTEGER PRIMARY KEY REFERENCES admin_users(id) ON DELETE CASCADE,
    phrases TEXT NOT NULL,
    made_at TEXT NOT NULL
);
CREATE TABLE user_ai_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE user_avatars (
    user_id INTEGER PRIMARY KEY REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    choice INTEGER,
    file_name TEXT UNIQUE,
    updated_at TEXT NOT NULL,
    CHECK ((kind = 'drawn' AND choice IS NOT NULL AND choice >= 1 AND file_name IS NULL)
        OR (kind = 'upload' AND file_name IS NOT NULL AND choice IS NULL))
);
CREATE TABLE user_download_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    requested_at TEXT NOT NULL,
    done_at TEXT
, started INTEGER NOT NULL DEFAULT 0, started_seasons TEXT, asked_seasons TEXT);
CREATE TABLE user_pick_opens (
    pick_id INTEGER PRIMARY KEY REFERENCES user_picks(id) ON DELETE CASCADE,
    opened_at TEXT NOT NULL
);
CREATE TABLE user_pick_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT
, intro TEXT);
CREATE TABLE user_picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    title TEXT NOT NULL,
    year INTEGER,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    imdb_id TEXT,
    description TEXT,
    reason TEXT,
    -- JSON list of the titles this person played that led to the pick.
    because_of TEXT,
    poster_url TEXT,
    trailer_url TEXT,
    rating REAL,
    rt_rating TEXT,
    tagline TEXT,
    runtime INTEGER,
    genres TEXT,
    cast_json TEXT,
    director TEXT,
    trailer_key TEXT,
    imdb_rating TEXT,
    metascore TEXT,
    backdrop_url TEXT,
    -- 1 when plays in Plex's own apps were among what the batch was made from.
    uses_plex INTEGER NOT NULL DEFAULT 0,
    batch_id TEXT NOT NULL,
    downloaded_at TEXT,
    created_at TEXT NOT NULL,
    adult_checked INTEGER, fit_score INTEGER, fit_parts TEXT, fit_at TEXT,
    UNIQUE (username, batch_id, media_type, tmdb_id)
);
CREATE TABLE user_rating_asks (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL DEFAULT 0,
    asked_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id, season_number)
);
CREATE TABLE user_ratings (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    level INTEGER NOT NULL CHECK (level IN (-2, -1, 1, 2)),
    title TEXT,
    year INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id)
);
CREATE TABLE user_searches (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    phrase_key TEXT NOT NULL,
    phrase TEXT NOT NULL CHECK (length(phrase) BETWEEN 1 AND 200),
    searched_at TEXT NOT NULL,
    PRIMARY KEY (user_id, phrase_key)
);
CREATE TABLE user_seen_titles (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    through_season INTEGER CHECK ((media_type = 'tv') = (through_season IS NOT NULL)),
    episodes TEXT,
    partly INTEGER NOT NULL DEFAULT 0,
    in_library INTEGER NOT NULL DEFAULT 0,
    title TEXT,
    year INTEGER,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id)
);
CREATE TABLE user_style_choices (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    name TEXT NOT NULL,
    anchors TEXT NOT NULL DEFAULT '[]',
    choice INTEGER NOT NULL CHECK (choice IN (-1, 1)),
    chosen_at TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE user_taste_chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('person', 'mediaman')),
    text TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 500),
    at TEXT NOT NULL
);
CREATE TABLE user_track_choices (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    rating_key TEXT NOT NULL,
    audio_stream_id TEXT,
    audio_lang TEXT,
    subtitle TEXT CHECK (subtitle IN ('off', 'on')),
    subtitle_stream_id TEXT,
    subtitle_lang TEXT,
    subtitle_forced INTEGER NOT NULL DEFAULT 0,
    subtitle_hearing_impaired INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, title_key)
);
CREATE TABLE watch_dismissed (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    dismissed_at TEXT NOT NULL,
    PRIMARY KEY (username, title_key)
);
CREATE TABLE watch_progress (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    rating_key TEXT NOT NULL,
    media_item_id TEXT,
    show_rating_key TEXT,
    position_s REAL NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0,
    watched INTEGER NOT NULL DEFAULT 0,
    credited_at TEXT,
    updated_at TEXT NOT NULL, seen_at TEXT, marked_at TEXT,
    PRIMARY KEY (username, rating_key)
);
CREATE TABLE watch_together (
    title_key TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    with_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (title_key, user_id, with_id),
    CHECK (user_id < with_id)
);
CREATE INDEX idx_admin_sessions_expires ON admin_sessions(expires_at);
CREATE UNIQUE INDEX idx_admin_sessions_public_id
    ON admin_sessions(public_id);
CREATE UNIQUE INDEX idx_admin_sessions_token_hash ON admin_sessions(token_hash);
CREATE INDEX idx_admin_sessions_username ON admin_sessions(username);
CREATE INDEX idx_asks_title ON asks(user_id, media_type, tmdb_id);
CREATE INDEX idx_audit_log_action ON audit_log(action);
CREATE INDEX idx_audit_log_action_created
    ON audit_log(action, created_at);
CREATE INDEX idx_audit_log_actor ON audit_log(actor) WHERE actor IS NOT NULL;
CREATE INDEX idx_audit_log_actor_id_created
    ON audit_log(actor_id, created_at);
CREATE INDEX idx_audit_log_created
    ON audit_log(created_at);
CREATE INDEX idx_audit_log_media
    ON audit_log(media_item_id);
CREATE INDEX idx_cast_tickets_expires ON cast_tickets (expires_at);
CREATE INDEX idx_cast_tickets_session ON cast_tickets (session_hash);
CREATE INDEX idx_cast_tickets_stream ON cast_tickets (stream_id);
CREATE INDEX idx_cast_tickets_title ON cast_tickets (username, rating_key);
CREATE INDEX idx_delete_intents_completed ON delete_intents(completed_at) WHERE completed_at IS NULL;
CREATE INDEX idx_deleted_media_tmdb_id ON deleted_media(tmdb_id);
CREATE INDEX idx_download_notifications_claimed ON download_notifications(claimed_at) WHERE notified=2;
CREATE INDEX idx_download_notifications_title ON download_notifications(title);
CREATE INDEX idx_download_notifications_tmdb_id ON download_notifications(tmdb_id);
CREATE INDEX idx_engine_blocklist_guid ON engine_blocklist(guid);
CREATE INDEX idx_engine_blocklist_indexer_id ON engine_blocklist(indexer_id);
CREATE INDEX idx_engine_blocklist_release_title ON engine_blocklist(release_title);
CREATE INDEX idx_engine_blocklist_title ON engine_blocklist(kind, title_id);
CREATE INDEX idx_engine_episode_files_grab
    ON engine_episode_files(imported_from_grab_id);
CREATE INDEX idx_engine_episode_files_other_show
    ON engine_episode_files(other_show_state) WHERE other_show_state IS NOT NULL;
CREATE INDEX idx_engine_episode_files_series_id
    ON engine_episode_files(series_id);
CREATE INDEX idx_engine_episodes_air_date ON engine_episodes(air_date_utc);
CREATE INDEX idx_engine_episodes_file_id ON engine_episodes(file_id);
CREATE INDEX idx_engine_episodes_number
    ON engine_episodes(series_id, season_number, episode_number);
CREATE INDEX idx_engine_episodes_tmdb_episode_id
    ON engine_episodes(tmdb_episode_id);
CREATE INDEX idx_engine_episodes_tvdb_episode_id
    ON engine_episodes(tvdb_episode_id);
CREATE INDEX idx_engine_events_at ON engine_events(at);
CREATE INDEX idx_engine_events_grab_id ON engine_events(grab_id);
CREATE INDEX idx_engine_events_title ON engine_events(title_kind, tmdb_id, id);
CREATE UNIQUE INDEX idx_engine_grab_items_active_episode
    ON engine_grab_items(episode_id) WHERE active = 1 AND episode_id IS NOT NULL;
CREATE UNIQUE INDEX idx_engine_grab_items_active_movie
    ON engine_grab_items(movie_id) WHERE active = 1 AND movie_id IS NOT NULL;
CREATE INDEX idx_engine_grab_items_episode_id ON engine_grab_items(episode_id);
CREATE INDEX idx_engine_grab_items_grab_id ON engine_grab_items(grab_id);
CREATE INDEX idx_engine_grab_items_movie_id ON engine_grab_items(movie_id);
CREATE INDEX idx_engine_grabs_client_id ON engine_grabs(client_id);
CREATE INDEX idx_engine_grabs_created_at ON engine_grabs(created_at);
CREATE INDEX idx_engine_grabs_indexer_id ON engine_grabs(indexer_id);
CREATE INDEX idx_engine_grabs_requested_by ON engine_grabs(requested_by);
CREATE INDEX idx_engine_grabs_state ON engine_grabs(state);
CREATE INDEX idx_engine_grabs_title ON engine_grabs(kind, title_id);
CREATE INDEX idx_engine_import_steps_grab_id ON engine_import_steps(grab_id);
CREATE INDEX idx_engine_library_settings_profile_id
    ON engine_library_settings(profile_id);
CREATE INDEX idx_engine_library_settings_root_folder_id
    ON engine_library_settings(root_folder_id);
CREATE INDEX idx_engine_movie_files_grab
    ON engine_movie_files(imported_from_grab_id);
CREATE INDEX idx_engine_movie_files_movie_id ON engine_movie_files(movie_id);
CREATE INDEX idx_engine_movies_added_by ON engine_movies(added_by);
CREATE INDEX idx_engine_movies_file_id ON engine_movies(file_id);
CREATE INDEX idx_engine_movies_profile_id ON engine_movies(profile_id);
CREATE INDEX idx_engine_movies_root_folder_id ON engine_movies(root_folder_id);
CREATE INDEX idx_engine_plex_scans_requested_at ON engine_plex_scans(requested_at);
CREATE INDEX idx_engine_plex_scans_state ON engine_plex_scans(state);
CREATE INDEX idx_engine_release_candidates_expires_at
    ON engine_release_candidates(expires_at);
CREATE INDEX idx_engine_release_candidates_indexer_id
    ON engine_release_candidates(indexer_id);
CREATE INDEX idx_engine_release_candidates_job
    ON engine_release_candidates(search_job_id);
CREATE INDEX idx_engine_remote_path_mappings_client_id
    ON engine_remote_path_mappings(client_id);
CREATE INDEX idx_engine_search_jobs_created_at ON engine_search_jobs(created_at);
CREATE INDEX idx_engine_search_jobs_requested_by ON engine_search_jobs(requested_by);
CREATE INDEX idx_engine_search_jobs_title ON engine_search_jobs(kind, title_id);
CREATE INDEX idx_engine_series_added_by ON engine_series(added_by);
CREATE INDEX idx_engine_series_profile_id ON engine_series(profile_id);
CREATE INDEX idx_engine_series_root_folder_id ON engine_series(root_folder_id);
CREATE INDEX idx_engine_series_tvdb_id ON engine_series(tvdb_id);
CREATE INDEX idx_engine_shadow_decisions_decided_at ON engine_shadow_decisions(decided_at);
CREATE INDEX idx_engine_title_aliases_title ON engine_title_aliases(kind, title_id);
CREATE UNIQUE INDEX idx_engine_title_aliases_unique
    ON engine_title_aliases(kind, title_id, alias_normalised, COALESCE(season_number, -1), source);
CREATE INDEX idx_engine_wanted_attempts_next
    ON engine_wanted_attempts(next_search_at);
CREATE INDEX idx_language_copies_item ON language_copies(rating_key);
CREATE INDEX idx_language_copies_season ON language_copies(season_key);
CREATE INDEX idx_mcp_connections_prev ON mcp_connections(prev_refresh_hash);
CREATE INDEX idx_mcp_connections_user ON mcp_connections(user_id);
CREATE INDEX idx_mcp_spent_refresh_connection ON mcp_spent_refresh(connection_id);
CREATE INDEX idx_media_items_file_path ON media_items(file_path);
CREATE INDEX idx_media_items_media_type ON media_items(media_type);
CREATE INDEX idx_media_items_plex_library_id ON media_items(plex_library_id);
CREATE INDEX idx_media_items_show_rating_key ON media_items(show_rating_key);
CREATE INDEX idx_media_items_tmdb_id
    ON media_items(COALESCE(tmdb_id, last_tmdb_id));
CREATE INDEX idx_media_items_tvdb_id
    ON media_items(COALESCE(tvdb_id, last_tvdb_id));
CREATE INDEX idx_newsletter_deliveries_action ON newsletter_deliveries(scheduled_action_id);
CREATE INDEX idx_oauth_access_tokens_connection ON oauth_access_tokens(connection_id);
CREATE INDEX idx_oauth_codes_user ON oauth_codes(user_id);
CREATE INDEX idx_plex_plays_user_title ON plex_plays(username, rating_key);
CREATE INDEX idx_plex_plays_user_viewed ON plex_plays(username, viewed_at);
CREATE INDEX idx_pruned_keeps_file_path ON pruned_keeps(file_path);
CREATE INDEX idx_pruned_keeps_media ON pruned_keeps(media_item_id);
CREATE INDEX idx_pruned_show_seasons_file_path ON pruned_show_seasons(file_path);
CREATE INDEX idx_pruned_show_seasons_show ON pruned_show_seasons(show_rating_key);
CREATE INDEX idx_pruned_watches_file_path ON pruned_watches(file_path);
CREATE INDEX idx_pruned_watches_tmdb_id
    ON pruned_watches(COALESCE(tmdb_id, last_tmdb_id));
CREATE INDEX idx_pruned_watches_tvdb_id
    ON pruned_watches(COALESCE(tvdb_id, last_tvdb_id));
CREATE INDEX idx_reauth_tickets_username ON reauth_tickets(username);
CREATE INDEX idx_scheduled_actions_execute ON scheduled_actions(execute_at);
CREATE INDEX idx_scheduled_actions_media ON scheduled_actions(media_item_id);
CREATE INDEX idx_scheduled_actions_token ON scheduled_actions(token);
CREATE UNIQUE INDEX idx_scheduled_actions_token_hash ON scheduled_actions(token_hash) WHERE token_hash IS NOT NULL;
CREATE UNIQUE INDEX idx_scheduled_actions_unique_active_deletion ON scheduled_actions(media_item_id) WHERE action='scheduled_deletion'   AND token_used=0   AND (delete_status IS NULL OR delete_status='pending');
CREATE UNIQUE INDEX idx_show_moves_open ON show_moves(series_id)
    WHERE state IN ('running', 'stopped');
CREATE INDEX idx_taste_portrait_runs_started ON taste_portrait_runs(started_at);
CREATE INDEX idx_taste_portrait_runs_user ON taste_portrait_runs(user_id, started_at);
CREATE INDEX idx_title_swaps_step ON title_swaps(step);
CREATE INDEX idx_title_swaps_target ON title_swaps(service, arr_id);
CREATE INDEX idx_tv_people_user ON tv_people(user_id);
CREATE INDEX idx_tvs_owner ON tvs(owner_id);
CREATE INDEX idx_used_download_tokens_expires ON used_download_tokens(expires_at);
CREATE INDEX idx_user_ai_answers_user_made ON user_ai_answers(user_id, made_at);
CREATE INDEX idx_user_ai_runs_started ON user_ai_runs(started_at);
CREATE INDEX idx_user_ai_runs_user ON user_ai_runs(user_id, kind, started_at);
CREATE INDEX idx_user_download_requests_title
    ON user_download_requests(media_type, tmdb_id);
CREATE INDEX idx_user_pick_runs_started ON user_pick_runs(started_at);
CREATE INDEX idx_user_pick_runs_user ON user_pick_runs(username, started_at);
CREATE INDEX idx_user_picks_user_batch ON user_picks(username, batch_id);
CREATE INDEX idx_user_searches_user_searched ON user_searches(user_id, searched_at);
CREATE INDEX idx_user_taste_chat_user ON user_taste_chat(user_id, id);
CREATE INDEX idx_watch_progress_media_item ON watch_progress(media_item_id);
CREATE INDEX idx_watch_progress_user_updated ON watch_progress(username, updated_at);
CREATE INDEX idx_watch_together_with ON watch_together(with_id);
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit_log rows are append-only'); END;
CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit_log rows are append-only'); END;
CREATE TRIGGER mcp_end_with_password
AFTER UPDATE OF password_hash, must_change_password ON admin_users
WHEN NEW.password_hash <> OLD.password_hash OR NEW.must_change_password = 1
BEGIN
    DELETE FROM oauth_access_tokens WHERE connection_id IN
        (SELECT id FROM mcp_connections WHERE user_id = NEW.id);
    DELETE FROM mcp_confirmations WHERE connection_id IN
        (SELECT id FROM mcp_connections WHERE user_id = NEW.id);
    DELETE FROM mcp_connections WHERE user_id = NEW.id;
    DELETE FROM oauth_codes WHERE user_id = NEW.id;
END;
CREATE TRIGGER tv_people_end_with_password
BEFORE UPDATE OF password_hash, must_change_password ON admin_users
WHEN NEW.password_hash <> OLD.password_hash OR NEW.must_change_password = 1
BEGIN
    DELETE FROM tv_people WHERE user_id = NEW.id;
    UPDATE tvs SET owner_id = (
        SELECT p.user_id FROM tv_people p WHERE p.tv_id = tvs.id ORDER BY p.paired_at, p.user_id LIMIT 1)
    WHERE owner_id = NEW.id AND EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = tvs.id);
END;
CREATE TRIGGER tv_people_first
AFTER INSERT ON tvs WHEN NEW.kind = 'page'
BEGIN
    INSERT OR IGNORE INTO tv_people (tv_id, user_id, paired_at)
        VALUES (NEW.id, NEW.owner_id, NEW.created_at);
END;
CREATE TRIGGER tv_people_handed_over
AFTER UPDATE OF token_hash, owner_id ON tvs
WHEN NEW.kind = 'page' AND NEW.token_hash IS NOT OLD.token_hash
    AND NEW.owner_id IS NOT OLD.owner_id
BEGIN
    DELETE FROM tv_people WHERE tv_id = NEW.id;
    INSERT INTO tv_people (tv_id, user_id, paired_at)
        VALUES (NEW.id, NEW.owner_id, COALESCE(NEW.last_seen_at, NEW.created_at));
END;
CREATE TRIGGER tv_people_outlive_owner
BEFORE DELETE ON admin_users
BEGIN
    DELETE FROM tv_people WHERE user_id = OLD.id;
    UPDATE tvs SET owner_id = (
        SELECT p.user_id FROM tv_people p WHERE p.tv_id = tvs.id ORDER BY p.paired_at, p.user_id LIMIT 1)
    WHERE owner_id = OLD.id AND EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = tvs.id);
END;
CREATE TRIGGER tv_people_viewer_left
AFTER DELETE ON tv_people
BEGIN
    UPDATE tvs SET viewer_id = NULL, viewer_gone = 1
        WHERE id = OLD.tv_id AND viewer_id = OLD.user_id;
END;
CREATE TRIGGER tvs_end_with_password
AFTER UPDATE OF password_hash, must_change_password ON admin_users
WHEN NEW.password_hash <> OLD.password_hash OR NEW.must_change_password = 1
BEGIN
    DELETE FROM tvs WHERE owner_id = NEW.id;
END;
CREATE TRIGGER user_ai_answers_bound
AFTER INSERT ON user_ai_answers
BEGIN
    DELETE FROM user_ai_answers WHERE user_id = NEW.user_id AND rowid NOT IN (
        SELECT rowid FROM user_ai_answers WHERE user_id = NEW.user_id
        ORDER BY made_at DESC, rowid DESC LIMIT 100);
END;
CREATE TRIGGER user_searches_bound
AFTER INSERT ON user_searches
BEGIN
    DELETE FROM user_searches WHERE user_id = NEW.user_id AND phrase_key NOT IN (
        SELECT phrase_key FROM user_searches WHERE user_id = NEW.user_id
        ORDER BY searched_at DESC, rowid DESC LIMIT 50);
END;
CREATE TRIGGER user_taste_chat_bound
AFTER INSERT ON user_taste_chat
BEGIN
    DELETE FROM user_taste_chat WHERE user_id = NEW.user_id AND id NOT IN (
        SELECT id FROM user_taste_chat WHERE user_id = NEW.user_id ORDER BY id DESC LIMIT 40);
END;
CREATE TRIGGER watch_together_unpaired
AFTER DELETE ON tv_people
BEGIN
    DELETE FROM watch_together WHERE OLD.user_id IN (user_id, with_id)
        AND NOT EXISTS (SELECT 1 FROM tv_people mine
            JOIN tv_people theirs ON theirs.tv_id = mine.tv_id
            WHERE mine.user_id = watch_together.user_id
            AND theirs.user_id = watch_together.with_id);
END;
PRAGMA user_version = 36;
