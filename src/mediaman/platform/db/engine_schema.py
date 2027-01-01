"""Schema of the built-in download engine's tables.

Run by mediaman.platform.db.init_db right after ``schema_definition`` on every open. Every
table is prefixed ``engine_``. Foreign keys run only between engine tables, plus
``admin_users`` for the people who asked for something.

While the engine has never been switched on, a database with no quality profile is given one
for films and one for TV (DEFAULT_PROFILE_NAMES): a newly set up library takes its kind's,
as does one already set up with none.
"""

from __future__ import annotations

import sqlite3

# Written by engine.restart.mark_switched_on the first time the engine runs switched on.
SWITCHED_ON_KEY = "switched_on_at"
# By kind. Names neither Sonarr nor Radarr ships: their import reuses a profile of the same name.
DEFAULT_PROFILE_NAMES = {"movie": "1080p films", "tv": "1080p TV"}
# The NZBGet category each kind of library's downloads go to when the client names none.
DEFAULT_CATEGORIES = {"movie": "mm-movies", "tv": "mm-tv", "anime": "mm-anime"}

ENGINE_SCHEMA = """
-- Value lists that will grow (states, steps, origins, reasons, sources) are checked in
-- code, not here, so widening one needs no table rebuild.

-- Key/value facts about the engine itself, such as when it was first switched on.
CREATE TABLE IF NOT EXISTS engine_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- === Titles: where media lives and how it is judged ===

-- A disk in use, being added, emptied, or gone; path is the folder its library folders are made
-- in. Its state never rewrites its files' rows.
CREATE TABLE IF NOT EXISTS engine_disks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    -- 0: serves only the libraries it had before disks could be shared.
    shared INTEGER NOT NULL DEFAULT 0 CHECK (shared IN (0, 1)),
    -- adding | in_use | emptying | empty | gone
    state TEXT NOT NULL DEFAULT 'in_use',
    -- JSON {folders|plex|nzbget: {state: todo|doing|done|failed, code, said, since}}
    setup TEXT,
    -- What a person typed as where Plex sees it.
    plex_path TEXT,
    -- Bytes a second.
    speed INTEGER,
    measured_at TEXT,
    -- The counted absence.
    away_since TEXT,
    away_seconds INTEGER DEFAULT 0,
    looked_at TEXT,
    asked_at TEXT,
    -- coming | NULL
    answer TEXT,
    gone_at TEXT,
    -- JSON {kept, partly, others, by: week|person}
    gone_said TEXT,
    emptying_at TEXT,
    -- JSON list of media item ids: the titles a person gave leave to evict for emptying it.
    leave TEXT,
    back_at TEXT,
    -- While mediaman cannot see it: 1 Plex reads it, 0 it does not, NULL not asked.
    plex_sees INTEGER,
    -- JSON [{at, code}]
    errors TEXT,
    bad_since TEXT,
    tested_at TEXT,
    added_at TEXT NOT NULL
);

-- A folder the engine may put media in, one per kind of media.
CREATE TABLE IF NOT EXISTS engine_root_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv', 'anime')),
    path TEXT NOT NULL UNIQUE,
    added_at TEXT NOT NULL,
    -- Kept once given.
    disk_id INTEGER REFERENCES engine_disks(id) ON DELETE SET NULL,
    plex_library_id TEXT,
    -- The download client's category for this folder; NULL takes the client's for the kind.
    category TEXT,
    plex_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_engine_root_folders_disk_id ON engine_root_folders(disk_id);

-- A named set of quality bounds and language rules. The bounds are ladder names.
CREATE TABLE IF NOT EXISTS engine_quality_profiles (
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
    max_mb_per_min REAL,
    -- 1 for rules made for single titles, which stay a named set while one library uses them.
    for_titles INTEGER NOT NULL DEFAULT 0,
    -- 1 while rules are as the Quality & Files page made them for a library: only those are
    -- deleted when no one uses them any more.
    page_made INTEGER NOT NULL DEFAULT 0
);

-- The profile, root folder and defaults a Plex library gives the titles added to it.
-- This is the only link between a library and its root folder.
CREATE TABLE IF NOT EXISTS engine_library_settings (
    plex_library_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv', 'anime')),
    profile_id INTEGER REFERENCES engine_quality_profiles(id) ON DELETE SET NULL,
    root_folder_id INTEGER REFERENCES engine_root_folders(id) ON DELETE SET NULL,
    series_type_default TEXT NOT NULL DEFAULT 'standard'
        CHECK (series_type_default IN ('standard', 'anime')),
    monitor_new TEXT NOT NULL DEFAULT 'all' CHECK (monitor_new IN ('all', 'future', 'none'))
);
CREATE INDEX IF NOT EXISTS idx_engine_library_settings_profile_id
    ON engine_library_settings(profile_id);
CREATE INDEX IF NOT EXISTS idx_engine_library_settings_root_folder_id
    ON engine_library_settings(root_folder_id);

-- A series the engine tracks. numbering_source is 'tmdb' or 'frozen'.
-- path is stored once, relative to the root folder. A NULL profile_id means the library's.
CREATE TABLE IF NOT EXISTS engine_series (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER NOT NULL UNIQUE,
    tvdb_id INTEGER,
    imdb_id TEXT,
    tvmaze_id INTEGER,
    title TEXT NOT NULL,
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
    last_refreshed_at TEXT,
    -- Set when the owner evicted the whole show, so the seasons the source adds later are
    -- evicted as they appear; cleared when the whole show is wanted again.
    evicted_whole INTEGER NOT NULL DEFAULT 0 CHECK (evicted_whole IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_engine_series_path ON engine_series(path);
CREATE INDEX IF NOT EXISTS idx_engine_series_tvdb_id ON engine_series(tvdb_id);
CREATE INDEX IF NOT EXISTS idx_engine_series_profile_id ON engine_series(profile_id);
CREATE INDEX IF NOT EXISTS idx_engine_series_root_folder_id ON engine_series(root_folder_id);

-- One season of a series. evicted_at is set while its files were removed on purpose.
CREATE TABLE IF NOT EXISTS engine_seasons (
    series_id INTEGER NOT NULL REFERENCES engine_series(id) ON DELETE CASCADE,
    season_number INTEGER NOT NULL,
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    evicted_at TEXT,
    PRIMARY KEY (series_id, season_number)
);

-- A file of an episode, with the quality it was judged to have. quality_known = 0
-- means unknown, which counts as at cutoff.
CREATE TABLE IF NOT EXISTS engine_episode_files (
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
    imported_from_grab_id INTEGER REFERENCES engine_grabs(id) ON DELETE SET NULL,
    -- 1 while nothing is to take the file's place by itself: a person stopped a copy of it.
    upgrades_stopped INTEGER NOT NULL DEFAULT 0,
    -- The show of the same name a file turned out to be of, what is done about it, and its
    -- state from before a person answered: what was known of it, whatever is done about it.
    other_show TEXT,
    other_show_state TEXT,
    other_show_why TEXT,
    -- How long the file runs, read once where that may tell two shows of one name apart.
    length_seconds REAL,
    -- The file that took this one's place, which then waits to be deleted; 0 where none is left
    -- that did.
    replaced_by INTEGER,
    -- Where the file lies when that is not the title's own root folder and folder.
    root_folder_id INTEGER REFERENCES engine_root_folders(id),
    folder TEXT
);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_root ON engine_episode_files(root_folder_id);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_folder ON engine_episode_files(folder)
    WHERE folder IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_series_id
    ON engine_episode_files(series_id);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_grab
    ON engine_episode_files(imported_from_grab_id);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_other_show
    ON engine_episode_files(other_show_state) WHERE other_show_state IS NOT NULL;

-- One episode. The TMDB and TVDB episode ids are indexed but not unique: a frozen
-- numbering can split or merge episodes so two rows share one id.
CREATE TABLE IF NOT EXISTS engine_episodes (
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
    -- The night the episode aired where it was shown, an ISO date and as its releases are named;
    -- air_date_utc may be on the day after. NULL when that night is unsure.
    aired_on TEXT,
    -- This episode's length in minutes when the source gives one, else the series' applies.
    runtime_minutes INTEGER CHECK (runtime_minutes > 0),
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    file_id INTEGER REFERENCES engine_episode_files(id) ON DELETE SET NULL,
    -- When a refresh first found the source not listing this episode; NULL while it does.
    gone_from_source_at TEXT,
    -- What a refresh found odd about where the source numbers this episode; NULL while nothing.
    review_reason TEXT,
    -- The last cross-check of the sources: 1 disputed, 0 agreed, NULL never checked.
    source_disputed INTEGER
        CHECK (source_disputed IN (0, 1)),
    -- 1 when a person accepted the episode's numbering; a refresh does not flag it again
    -- until its number, or the source's number for it, changes.
    numbering_settled INTEGER NOT NULL DEFAULT 0
        CHECK (numbering_settled IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_engine_episodes_number
    ON engine_episodes(series_id, season_number, episode_number);
CREATE INDEX IF NOT EXISTS idx_engine_episodes_tmdb_episode_id
    ON engine_episodes(tmdb_episode_id);
CREATE INDEX IF NOT EXISTS idx_engine_episodes_tvdb_episode_id
    ON engine_episodes(tvdb_episode_id);
CREATE INDEX IF NOT EXISTS idx_engine_episodes_file_id ON engine_episodes(file_id);
CREATE INDEX IF NOT EXISTS idx_engine_episodes_air_date ON engine_episodes(air_date_utc);

-- A movie the engine tracks; file_id is its current file.
CREATE TABLE IF NOT EXISTS engine_movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER NOT NULL UNIQUE,
    imdb_id TEXT,
    title TEXT NOT NULL,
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
    file_id INTEGER REFERENCES engine_movie_files(id) ON DELETE SET NULL,
    added_at TEXT NOT NULL,
    last_refreshed_at TEXT,
    -- The film's home or digital release date as the source gives it (an ISO date); NULL
    -- when unknown.
    release_date TEXT,
    -- The years of its premiere and cinema dates, as "2014,2015"; NULL until a refresh fills
    -- it, empty when TMDB has none.
    release_years TEXT
);
CREATE INDEX IF NOT EXISTS idx_engine_movies_path ON engine_movies(path);
CREATE INDEX IF NOT EXISTS idx_engine_movies_imdb_id ON engine_movies(imdb_id);
CREATE INDEX IF NOT EXISTS idx_engine_movies_file_id ON engine_movies(file_id);
CREATE INDEX IF NOT EXISTS idx_engine_movies_profile_id ON engine_movies(profile_id);
CREATE INDEX IF NOT EXISTS idx_engine_movies_root_folder_id ON engine_movies(root_folder_id);

-- A file of a movie, with the same quality columns as an episode's.
CREATE TABLE IF NOT EXISTS engine_movie_files (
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
    imported_from_grab_id INTEGER REFERENCES engine_grabs(id) ON DELETE SET NULL,
    -- 1 while nothing is to take the file's place by itself: a person stopped a copy of it.
    upgrades_stopped INTEGER NOT NULL DEFAULT 0,
    -- The show of the same name a file turned out to be of, what is done about it, and its
    -- state from before a person answered: what was known of it, whatever is done about it.
    other_show TEXT,
    other_show_state TEXT,
    other_show_why TEXT,
    -- As of an episode's file.
    replaced_by INTEGER,
    -- Where the file lies when that is not the title's own root folder and folder.
    root_folder_id INTEGER REFERENCES engine_root_folders(id),
    folder TEXT
);
CREATE INDEX IF NOT EXISTS idx_engine_movie_files_root ON engine_movie_files(root_folder_id);
CREATE INDEX IF NOT EXISTS idx_engine_movie_files_folder ON engine_movie_files(folder)
    WHERE folder IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_engine_movie_files_movie_id ON engine_movie_files(movie_id);
CREATE INDEX IF NOT EXISTS idx_engine_movie_files_grab
    ON engine_movie_files(imported_from_grab_id);

-- Another name a title is known by. A NULL season_number covers every season.
-- title_id points at a series or a movie as kind says, so it has no foreign key.
-- alias_normalised is the alias in the form it is matched by; the caller writes it.
CREATE TABLE IF NOT EXISTS engine_title_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('series', 'movie')),
    title_id INTEGER NOT NULL,
    alias TEXT NOT NULL,
    alias_normalised TEXT NOT NULL,
    season_number INTEGER,
    source TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_engine_title_aliases_unique
    ON engine_title_aliases(kind, title_id, alias_normalised, COALESCE(season_number, -1), source);

-- === Configuration: indexers and download clients ===

-- A Usenet indexer. api_key is stored encrypted.
CREATE TABLE IF NOT EXISTS engine_indexers (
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
    added_at TEXT NOT NULL,
    expires_on TEXT,
    -- The nearest of the 30, 14 and 7 day marks mailed, or passed when the date was typed.
    expiry_notice INTEGER,
    -- 1 when the address led to this machine or its network when first asked; NULL until then.
    inside_address INTEGER
);

-- How an indexer has been behaving; one row per indexer, a field per field of the
-- in-memory status record.
CREATE TABLE IF NOT EXISTS engine_indexer_status (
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

-- A download client. password is stored encrypted.
CREATE TABLE IF NOT EXISTS engine_download_clients (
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

-- How a path the client reports maps to the same place on this machine.
CREATE TABLE IF NOT EXISTS engine_remote_path_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES engine_download_clients(id) ON DELETE CASCADE,
    remote_prefix TEXT NOT NULL,
    local_prefix TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_engine_remote_path_mappings_client_id
    ON engine_remote_path_mappings(client_id);

-- === State: each row is written before the outside effect it records ===

-- One search for a title or season, and how it ended. title_id points at a series
-- or a movie as kind says.
CREATE TABLE IF NOT EXISTS engine_search_jobs (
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
CREATE INDEX IF NOT EXISTS idx_engine_search_jobs_title ON engine_search_jobs(kind, title_id);
CREATE INDEX IF NOT EXISTS idx_engine_search_jobs_created_at ON engine_search_jobs(created_at);
CREATE INDEX IF NOT EXISTS idx_engine_search_jobs_requested_by ON engine_search_jobs(requested_by);

-- A release a search found. rejection is NULL for an accepted one.
CREATE TABLE IF NOT EXISTS engine_release_candidates (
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
CREATE INDEX IF NOT EXISTS idx_engine_release_candidates_indexer_id
    ON engine_release_candidates(indexer_id);
CREATE INDEX IF NOT EXISTS idx_engine_release_candidates_job
    ON engine_release_candidates(search_job_id);
CREATE INDEX IF NOT EXISTS idx_engine_release_candidates_expires_at
    ON engine_release_candidates(expires_at);

-- A release sent to a download client. tracking_id travels with it to the client.
-- The row is written in state 'sending' before the send.
CREATE TABLE IF NOT EXISTS engine_grabs (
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
    updated_at TEXT NOT NULL,
    -- 1 when a person asked for the download, so that fetching its next copy is theirs too.
    asked INTEGER NOT NULL DEFAULT 0,
    -- 1 when a person chose this very release, and so said that it is the title's.
    picked INTEGER NOT NULL DEFAULT 0,
    -- How long each video ran that was refused for its length alone, as JSON: its episodes, the
    -- seconds and its size.
    ran TEXT,
    -- 1 when its name left open whether it is the title's, and no person chose it: no title goes
    -- for its room.
    unsure INTEGER NOT NULL DEFAULT 0,
    -- Since when its import waits for someone who may only be watching the file it replaces.
    doubted_since TEXT,
    -- Where it is headed when that is not the title's own root folder.
    root_folder_id INTEGER REFERENCES engine_root_folders(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_root_folder_id ON engine_grabs(root_folder_id);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_state ON engine_grabs(state);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_title ON engine_grabs(kind, title_id);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_created_at ON engine_grabs(created_at);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_indexer_id ON engine_grabs(indexer_id);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_client_id ON engine_grabs(client_id);
CREATE INDEX IF NOT EXISTS idx_engine_grabs_requested_by ON engine_grabs(requested_by);

-- The episode or movie a grab is for; exactly one of the two is set. While active,
-- the partial unique indexes allow one grab per episode or movie.
CREATE TABLE IF NOT EXISTS engine_grab_items (
    grab_id INTEGER NOT NULL REFERENCES engine_grabs(id) ON DELETE CASCADE,
    episode_id INTEGER REFERENCES engine_episodes(id) ON DELETE CASCADE,
    movie_id INTEGER REFERENCES engine_movies(id) ON DELETE CASCADE,
    active INTEGER NOT NULL DEFAULT 1
        CHECK (active IN (0, 1)),
    CHECK ((episode_id IS NULL) != (movie_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_engine_grab_items_grab_id ON engine_grab_items(grab_id);
CREATE INDEX IF NOT EXISTS idx_engine_grab_items_episode_id ON engine_grab_items(episode_id);
CREATE INDEX IF NOT EXISTS idx_engine_grab_items_movie_id ON engine_grab_items(movie_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_engine_grab_items_active_episode
    ON engine_grab_items(episode_id) WHERE active = 1 AND episode_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_engine_grab_items_active_movie
    ON engine_grab_items(movie_id) WHERE active = 1 AND movie_id IS NOT NULL;

-- One import of a finished grab, recorded step by step so a crash can resume it.
CREATE TABLE IF NOT EXISTS engine_import_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grab_id INTEGER NOT NULL REFERENCES engine_grabs(id) ON DELETE CASCADE,
    source_path TEXT NOT NULL,
    temp_path TEXT,
    target_path TEXT,
    -- The file this import replaces, the first of several; an episode or a movie file as the
    -- grab's kind says.
    old_file_id INTEGER,
    step TEXT NOT NULL DEFAULT 'planned',
    error TEXT,
    updated_at TEXT NOT NULL,
    -- The size of the file to import: what a stopped import may take back out of the library.
    size_bytes INTEGER
);
CREATE INDEX IF NOT EXISTS idx_engine_import_steps_grab_id ON engine_import_steps(grab_id);

-- A release not to grab again.
CREATE TABLE IF NOT EXISTS engine_blocklist (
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
CREATE INDEX IF NOT EXISTS idx_engine_blocklist_guid ON engine_blocklist(guid);
CREATE INDEX IF NOT EXISTS idx_engine_blocklist_indexer_id ON engine_blocklist(indexer_id);
CREATE INDEX IF NOT EXISTS idx_engine_blocklist_title ON engine_blocklist(kind, title_id);
CREATE INDEX IF NOT EXISTS idx_engine_blocklist_release_title ON engine_blocklist(release_title);

-- How often searching for a title or season has failed.
-- season_number is -1 for a movie.
CREATE TABLE IF NOT EXISTS engine_wanted_attempts (
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
    title_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL DEFAULT -1,
    failures INTEGER NOT NULL DEFAULT 0,
    last_search_at TEXT,
    gave_up_at TEXT,
    reset_at TEXT,
    PRIMARY KEY (kind, title_id, season_number)
);

-- A request to Plex to scan a folder after an import.
CREATE TABLE IF NOT EXISTS engine_plex_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id TEXT NOT NULL,
    folder TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    sent_at TEXT,
    state TEXT NOT NULL DEFAULT 'planned'
);
CREATE INDEX IF NOT EXISTS idx_engine_plex_scans_state ON engine_plex_scans(state);

-- A file just imported whose credits Plex is still to be asked for, by its path as Plex names it.
CREATE TABLE IF NOT EXISTS engine_plex_credits (
    file TEXT PRIMARY KEY,
    noted_at TEXT NOT NULL
);

-- What happened to each download, one row per change worth showing, written in the
-- transaction of the change. id is the sequence number readers resume from: AUTOINCREMENT
-- never reuses one, even after old rows are pruned. A row stands alone (no foreign keys):
-- the title's outside id and name are copied in, so it outlives the title and the grab.
CREATE TABLE IF NOT EXISTS engine_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    -- The grab's tracking id; for a title that gave up with no grab, a name of the search.
    ref TEXT NOT NULL,
    grab_id INTEGER,
    title_kind TEXT NOT NULL CHECK (title_kind IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    -- A JSON list of [season, episode] pairs; empty for a movie.
    episodes TEXT NOT NULL DEFAULT '[]',
    release_name TEXT NOT NULL DEFAULT '',
    quality TEXT NOT NULL DEFAULT '',
    replaced INTEGER NOT NULL DEFAULT 0 CHECK (replaced IN (0, 1)),
    retrying INTEGER NOT NULL DEFAULT 0 CHECK (retrying IN (0, 1)),
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_engine_events_at ON engine_events(at);
CREATE INDEX IF NOT EXISTS idx_engine_events_grab_id ON engine_events(grab_id);

-- === Disks: moving files between them ===

-- A film, or a season, to be moved from one disk to another.
CREATE TABLE IF NOT EXISTS engine_moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    title_id INTEGER NOT NULL,
    season INTEGER,
    from_disk INTEGER NOT NULL,
    to_disk INTEGER NOT NULL,
    -- room | emptying | asked
    why TEXT NOT NULL,
    -- queued | copying | copied | switched | done | failed | cancelled
    state TEXT NOT NULL DEFAULT 'queued',
    -- JSON [{file_id, from, to, size, made}]; made: this move wrote it.
    files TEXT NOT NULL DEFAULT '[]',
    bytes_total INTEGER NOT NULL DEFAULT 0,
    bytes_done INTEGER NOT NULL DEFAULT 0,
    asked_at TEXT NOT NULL,
    started_at TEXT,
    updated_at TEXT,
    tries INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_engine_moves_state ON engine_moves(state);

-- A film or episode that let go of a file because it was got again elsewhere, or its disk counts
-- as gone. The file's row stays, and says which disk it is on.
CREATE TABLE IF NOT EXISTS engine_parted_files (
    -- 'movie' or 'episode'; slot_id is the film's or the episode's id.
    kind TEXT NOT NULL,
    slot_id INTEGER NOT NULL,
    file_id INTEGER NOT NULL,
    parted_at TEXT NOT NULL,
    -- again | gone | left | unread
    why TEXT NOT NULL,
    evicted_at TEXT,
    PRIMARY KEY (kind, slot_id, file_id)
);
CREATE INDEX IF NOT EXISTS idx_engine_parted_files_file ON engine_parted_files(kind, file_id);

-- Where each file is: its own root folder and folder, else its title's.
CREATE VIEW IF NOT EXISTS engine_file_places AS
SELECT f.kind, f.file_id, f.title_id, r.id AS root_folder_id, r.path AS root, f.folder,
    f.relative_path,
    rtrim(r.path, '/') || '/' || f.folder || '/' || f.relative_path AS path
FROM (
    SELECT 'movie' AS kind, x.id AS file_id, x.movie_id AS title_id, x.relative_path,
        COALESCE(x.root_folder_id, t.root_folder_id) AS root_folder_id,
        COALESCE(x.folder, t.path) AS folder
    FROM engine_movie_files x JOIN engine_movies t ON t.id = x.movie_id
    UNION ALL
    SELECT 'episode', x.id, x.series_id, x.relative_path,
        COALESCE(x.root_folder_id, t.root_folder_id), COALESCE(x.folder, t.path)
    FROM engine_episode_files x JOIN engine_series t ON t.id = x.series_id
) f JOIN engine_root_folders r ON r.id = f.root_folder_id;

CREATE VIEW IF NOT EXISTS engine_grab_places AS
SELECT g.id AS grab_id, r.id AS root_folder_id, r.path AS root
FROM engine_grabs g
LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id
LEFT JOIN engine_series s ON g.kind = 'tv' AND s.id = g.title_id
JOIN engine_root_folders r
    ON r.id = COALESCE(g.root_folder_id, m.root_folder_id, s.root_folder_id);
"""


def add_default_profiles(conn: sqlite3.Connection) -> None:
    """1080p, upgraded up to Bluray and never a remux; 720p is taken until there is better.

    Only where there is no profile and the engine was never switched on: once it has been,
    the profiles are the owner's own. In the caller's transaction.
    """
    if conn.execute(
        "SELECT 1 FROM engine_quality_profiles UNION ALL SELECT 1 FROM engine_meta WHERE key = ?",
        (SWITCHED_ON_KEY,),
    ).fetchone():
        return
    conn.executemany(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, ?, 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p')",
        [(name, kind) for kind, name in DEFAULT_PROFILE_NAMES.items()],
    )
    conn.execute(
        "UPDATE engine_library_settings SET profile_id = (SELECT p.id FROM"
        " engine_quality_profiles p WHERE p.kind ="
        " CASE engine_library_settings.kind WHEN 'movie' THEN 'movie' ELSE 'tv' END)"
        " WHERE profile_id IS NULL"
    )
