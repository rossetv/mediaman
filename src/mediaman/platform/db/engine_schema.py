"""Schema of the built-in download engine's tables.

Applied by mediaman.platform.db.init_db right after ``schema_definition`` on every
open, through apply_engine_schema. Every table is prefixed ``engine_``. Foreign keys
run only between engine tables, plus ``admin_users`` for the people who added or
asked for something.

While the engine has never been switched on, a database with no quality profile is given one
for films and one for TV (DEFAULT_PROFILE_NAMES): a newly set up library takes its kind's,
as does one already set up with none.

``CREATE … IF NOT EXISTS`` never changes a table that already exists, so the tables
carry a version in ``engine_meta``. While the engine has never been switched on its
tables hold nothing worth keeping, and a database at another version has them
dropped and made again. The engine counts as switched on once switched_on_at is set
or any table the owner fills through settings (ENGINE_CONFIG_TABLES) has a row; from
then on a version change needs a written migration step, and opening the database is
refused until one exists. The two profiles mediaman added itself do not count.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3

# Raise whenever ENGINE_SCHEMA changes, record the new hash in ENGINE_SCHEMA_HASHES, and
# write a migration step if an engine may already be switched on or configured.
ENGINE_SCHEMA_VERSION = 7
# The ENGINE_SCHEMA hash (see engine_schema_hash) each version was released with.
ENGINE_SCHEMA_HASHES = {
    1: "bc396bebb1cfbf885b00af6aa91c41502aae5eb35423578ec10c3170d4325901",
    2: "faac89e1a7a703efaa86f9e0780f33b71650ca7ac7a82f24545e6e7efd851c14",
    3: "1f0249470b3d16a6236c8aca80a7ff5ea2482550f6b5ce9766edd68b0058ca1d",
    4: "0eb3b5d337bd918757184c266716b835f85208ca44d53e4d04974f2766132f0b",
    5: "e094ff63fff260e4ae28885f14b6fb1d494edf1574c21e6d8c64c69cebc252bd",
    6: "1035d04b88ece0934dba30f92d862f61036b6b7146e51942c6940bd6e9e42d3b",
    7: "420d0a51bca9a6f57405dcfe5b4faacb4f73a034f07c5ebc5b8fcd14624ff0df",
}
# Every table the owner fills through settings, as opposed to engine state (titles,
# grabs, jobs, scans, blocklist, files). A row in any of them is owner data that a
# rebuild would lose.
ENGINE_CONFIG_TABLES = frozenset(
    {
        "engine_root_folders",
        "engine_quality_profiles",
        "engine_library_settings",
        "engine_indexers",
        "engine_download_clients",
        "engine_remote_path_mappings",
    }
)
_VERSION_KEY = "schema_version"
# Set once the categories saved on download clients are the ones downloads go to.
_CATEGORIES_KEY = "client_categories_in_use"
# Written by engine.restart.mark_switched_on the first time the engine runs switched on.
SWITCHED_ON_KEY = "switched_on_at"
# By kind. Names neither Sonarr nor Radarr ships: their import reuses a profile of the same name.
DEFAULT_PROFILE_NAMES = {"movie": "1080p films", "tv": "1080p TV"}
# The NZBGet category each kind of library's downloads go to when the client names none.
DEFAULT_CATEGORIES = {"movie": "mm-movies", "tv": "mm-tv", "anime": "mm-anime"}

logger = logging.getLogger(__name__)


class EngineSchemaChangedError(RuntimeError):
    """The engine has been switched on and its tables are at another schema version."""


ENGINE_SCHEMA = """
-- Value lists that will grow (states, steps, origins, reasons, sources) are checked in
-- code, not here, so widening one needs no table rebuild.

-- Key/value facts about the engine itself: the schema version, and when the engine
-- was first switched on.
CREATE TABLE IF NOT EXISTS engine_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- === Titles: where media lives and how it is judged ===

-- A folder the engine may put media in, one per kind of media.
CREATE TABLE IF NOT EXISTS engine_root_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv', 'anime')),
    path TEXT NOT NULL UNIQUE,
    added_at TEXT NOT NULL
);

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
    max_mb_per_min REAL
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

-- A series the engine tracks. numbering_source is 'tmdb', 'tmdb_group:<id>' or 'frozen'.
-- path is stored once, relative to the root folder. A NULL profile_id means the library's.
CREATE TABLE IF NOT EXISTS engine_series (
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
    last_refreshed_at TEXT,
    -- Set when the owner evicted the whole show, so the seasons the source adds later are
    -- evicted as they appear; cleared when the whole show is wanted again.
    evicted_whole INTEGER NOT NULL DEFAULT 0 CHECK (evicted_whole IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_engine_series_tvdb_id ON engine_series(tvdb_id);
CREATE INDEX IF NOT EXISTS idx_engine_series_profile_id ON engine_series(profile_id);
CREATE INDEX IF NOT EXISTS idx_engine_series_root_folder_id ON engine_series(root_folder_id);
CREATE INDEX IF NOT EXISTS idx_engine_series_added_by ON engine_series(added_by);

-- One season of a series. evicted_at is set while its files were removed on purpose.
CREATE TABLE IF NOT EXISTS engine_seasons (
    series_id INTEGER NOT NULL REFERENCES engine_series(id) ON DELETE CASCADE,
    season_number INTEGER NOT NULL,
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    evicted_at TEXT,
    evicted_by_audit_id INTEGER,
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
    imported_from_grab_id INTEGER REFERENCES engine_grabs(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_series_id
    ON engine_episode_files(series_id);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_grab
    ON engine_episode_files(imported_from_grab_id);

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
    -- This episode's length in minutes when the source gives one, else the series' applies.
    runtime_minutes INTEGER CHECK (runtime_minutes > 0),
    monitored INTEGER NOT NULL DEFAULT 1
        CHECK (monitored IN (0, 1)),
    file_id INTEGER REFERENCES engine_episode_files(id) ON DELETE SET NULL,
    -- When a refresh first found the source not listing this episode; NULL while it does.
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
    -- until its number, or the source's number for it, changes.
    numbering_settled INTEGER NOT NULL DEFAULT 0
        CHECK (numbering_settled IN (0, 1)),
    -- The day it aired where it was shown, as an ISO date, when air_date_utc is a time, which may
    -- be on the next day in UTC; NULL when no source gives it, or air_date_utc is that day.
    aired_on TEXT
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
    last_refreshed_at TEXT,
    -- The film's home or digital release date as the source gives it (an ISO date); NULL
    -- when unknown.
    release_date TEXT
);
CREATE INDEX IF NOT EXISTS idx_engine_movies_file_id ON engine_movies(file_id);
CREATE INDEX IF NOT EXISTS idx_engine_movies_profile_id ON engine_movies(profile_id);
CREATE INDEX IF NOT EXISTS idx_engine_movies_root_folder_id ON engine_movies(root_folder_id);
CREATE INDEX IF NOT EXISTS idx_engine_movies_added_by ON engine_movies(added_by);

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
    imported_from_grab_id INTEGER REFERENCES engine_grabs(id) ON DELETE SET NULL
);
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
CREATE INDEX IF NOT EXISTS idx_engine_title_aliases_title ON engine_title_aliases(kind, title_id);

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
    added_at TEXT NOT NULL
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
    updated_at TEXT NOT NULL
);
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
    -- The file this import replaces; an episode or a movie file as the grab's kind says.
    old_file_id INTEGER,
    step TEXT NOT NULL DEFAULT 'planned',
    error TEXT,
    updated_at TEXT NOT NULL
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

-- How often searching for a title or season has failed and when to try next.
-- season_number is -1 for a movie.
CREATE TABLE IF NOT EXISTS engine_wanted_attempts (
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
CREATE INDEX IF NOT EXISTS idx_engine_wanted_attempts_next
    ON engine_wanted_attempts(next_search_at);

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
CREATE INDEX IF NOT EXISTS idx_engine_plex_scans_requested_at ON engine_plex_scans(requested_at);

-- What the engine would have grabbed while the gate is shadow. The same pick decided again
-- updates its row. The title's outside ids, name and episode numbers are copied in, so a row
-- reads on its own.
CREATE TABLE IF NOT EXISTS engine_shadow_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'tv')),
    title_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    -- NULL for a movie.
    season_number INTEGER,
    -- A JSON list of [season, episode] pairs; empty for a movie.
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
CREATE INDEX IF NOT EXISTS idx_engine_shadow_decisions_decided_at
    ON engine_shadow_decisions(decided_at);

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
CREATE INDEX IF NOT EXISTS idx_engine_events_title ON engine_events(title_kind, tmdb_id, id);
CREATE INDEX IF NOT EXISTS idx_engine_events_grab_id ON engine_events(grab_id);
"""


# Each step brings the tables from the version it is keyed by to the next, keeping every row.
# A step is frozen once released: it holds its own SQL, never a reference to ENGINE_SCHEMA.
_MIGRATIONS: dict[int, tuple[str, ...]] = {
    # 4 -> 5: the shadow decisions table, which is new and so holds nothing to carry over.
    4: (
        """CREATE TABLE IF NOT EXISTS engine_shadow_decisions (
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
        )""",
        "CREATE INDEX IF NOT EXISTS idx_engine_shadow_decisions_decided_at"
        " ON engine_shadow_decisions(decided_at)",
    ),
    # 5 -> 6: the events table, which is new and so holds nothing to carry over; a movie's
    # release date, empty until a refresh fills it; an index for calendar reads; and the
    # whole-show eviction flag, worked out for the shows already evicted.
    5: (
        """CREATE TABLE IF NOT EXISTS engine_events (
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
        )""",
        "CREATE INDEX IF NOT EXISTS idx_engine_events_at ON engine_events(at)",
        "CREATE INDEX IF NOT EXISTS idx_engine_events_title"
        " ON engine_events(title_kind, tmdb_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_engine_events_grab_id ON engine_events(grab_id)",
        "ALTER TABLE engine_movies ADD COLUMN release_date TEXT",
        "ALTER TABLE engine_series ADD COLUMN evicted_whole INTEGER NOT NULL DEFAULT 0"
        " CHECK (evicted_whole IN (0, 1))",
        # What the old inference counted as a whole-show eviction: no new seasons followed
        # and a season still evicted.
        "UPDATE engine_series SET evicted_whole = 1 WHERE monitor_new = 'none' AND EXISTS ("
        "SELECT 1 FROM engine_seasons n WHERE n.series_id = engine_series.id"
        " AND n.evicted_at IS NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_engine_episodes_air_date ON engine_episodes(air_date_utc)",
    ),
    # 6 -> 7: the day an episode aired where it was shown, empty until a refresh fills it.
    6: ("ALTER TABLE engine_episodes ADD COLUMN aired_on TEXT",),
}


def _can_migrate(version: str | None) -> bool:
    """Whether a step exists for every version from *version* up to the current one."""
    if version is None or not version.isdigit():
        return False
    return int(version) < ENGINE_SCHEMA_VERSION and all(
        n in _MIGRATIONS for n in range(int(version), ENGINE_SCHEMA_VERSION)
    )


def _engine_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'engine\\_%' ESCAPE '\\'"
    ).fetchall()
    return [r[0] for r in rows]


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def engine_schema_hash() -> str:
    """SHA-256 of ENGINE_SCHEMA with comments dropped and whitespace normalised."""
    code = re.sub(r"--[^\n]*", "", ENGINE_SCHEMA)
    return hashlib.sha256(" ".join(code.split()).encode()).hexdigest()


def _is_switched_on(conn: sqlite3.Connection, tables: list[str]) -> bool:
    if "engine_meta" in tables and _meta(conn, SWITCHED_ON_KEY) is not None:
        return True
    for table in sorted(ENGINE_CONFIG_TABLES & set(tables)):
        not_ours = " WHERE name NOT IN (?, ?)" if table == "engine_quality_profiles" else ""
        names = tuple(DEFAULT_PROFILE_NAMES.values()) if not_ours else ()
        if conn.execute(f'SELECT 1 FROM "{table}"{not_ours} LIMIT 1', names).fetchone():
            return True
    return False


def check_engine_schema(conn: sqlite3.Connection) -> None:
    """Raise EngineSchemaChangedError if apply_engine_schema would refuse; writes nothing."""
    tables = _engine_tables(conn)
    version = _meta(conn, _VERSION_KEY) if "engine_meta" in tables else None
    if (
        tables
        and version != str(ENGINE_SCHEMA_VERSION)
        and not _can_migrate(version)
        and _is_switched_on(conn, tables)
    ):
        raise EngineSchemaChangedError(
            f"the engine schema changed after the engine was set up (tables at version"
            f" {version}, this release needs {ENGINE_SCHEMA_VERSION}); its settings and data"
            " are kept untouched, and this needs a migration step or restoring the backup"
            " taken before the upgrade"
        )


def _name_categories_in_use(conn: sqlite3.Connection) -> None:
    """Once: every download used to go to the default category, whatever a client had saved,
    so a saved name that was never used becomes the one that was."""
    if _meta(conn, _CATEGORIES_KEY) is not None:
        return
    with conn:
        for kind, name in DEFAULT_CATEGORIES.items():
            # rationale: the column's name is made from a literal key, never from input.
            column = f"category_{kind}"
            unused = f"FROM engine_download_clients WHERE {column} NOT IN ('', ?)"  # nosec B608
            for row in conn.execute(f"SELECT {column} {unused}", (name,)).fetchall():
                logger.warning("the saved category %r was never used; it is now %r", row[0], name)
            conn.execute(
                f"UPDATE engine_download_clients SET {column} = ? WHERE {column} NOT IN ('', ?)",  # nosec B608
                (name, name),
            )
        conn.execute(
            "INSERT OR IGNORE INTO engine_meta (key, value) VALUES (?, '1')", (_CATEGORIES_KEY,)
        )


def apply_engine_schema(conn: sqlite3.Connection) -> None:
    """Create the engine tables at ENGINE_SCHEMA_VERSION, rebuilding them if allowed.

    Raises:
        EngineSchemaChangedError: The engine is switched on (see the module note) and
            its tables are at another version. Nothing is written then.
    """
    check_engine_schema(conn)
    tables = _engine_tables(conn)
    version = _meta(conn, _VERSION_KEY) if "engine_meta" in tables else None
    if tables and _can_migrate(version):
        _migrate(conn, int(version or 0))
    elif tables and version != str(ENGINE_SCHEMA_VERSION):
        _drop(conn, tables)
    conn.executescript(ENGINE_SCHEMA)
    if version != str(ENGINE_SCHEMA_VERSION):
        with conn:
            conn.execute(
                "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
                " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (_VERSION_KEY, str(ENGINE_SCHEMA_VERSION)),
            )
    _name_categories_in_use(conn)
    _add_default_profiles(conn)


def _add_default_profiles(conn: sqlite3.Connection) -> None:
    """1080p, upgraded up to Bluray and never a remux; 720p is taken until there is better.

    Only where there is no profile and the engine was never switched on: once it has been,
    the profiles are the owner's own.
    """
    if (
        _meta(conn, SWITCHED_ON_KEY) is not None
        or conn.execute("SELECT 1 FROM engine_quality_profiles LIMIT 1").fetchone()
    ):
        return
    with conn:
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


def _migrate(conn: sqlite3.Connection, version: int) -> None:
    """Run the steps from *version* up, and stamp the new version, in one transaction."""
    conn.commit()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for n in range(version, ENGINE_SCHEMA_VERSION):
            for statement in _MIGRATIONS[n]:
                conn.execute(statement)
        conn.execute(
            "UPDATE engine_meta SET value = ? WHERE key = ?",
            (str(ENGINE_SCHEMA_VERSION), _VERSION_KEY),
        )


def _drop(conn: sqlite3.Connection, tables: list[str]) -> None:
    # The engine tables reference each other in a cycle, so no drop order satisfies
    # the foreign keys; they are switched off for the drop. The pragma is ignored
    # inside a transaction, hence the commit first.
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for table in tables:
                conn.execute(f'DROP TABLE "{table}"')
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
