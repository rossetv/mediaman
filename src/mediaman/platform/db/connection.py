"""SQLite connection management and job-run helpers.

Schema DDL lives in mediaman.platform.db.schema_definition and is applied
in full on every init_db call.

Connection lifecycle
--------------------
The bootstrap thread calls set_connection early in startup, registering
the connection it opened (via init_db) as the owning-thread connection.
Subsequent threads call get_db, which lazily opens a fresh per-thread
connection configured via _configure_connection — the owning-thread
connection takes precedence when the calling thread matches, and the thread-local
connection serves all other callers.  open_thread_connection is the
explicit escape hatch for callers that need a brand-new, fully configured
connection outside the lazy-open mechanism.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import sqlite3
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

from mediaman.shared.time import now_iso, now_utc

from .engine_schema import apply_engine_schema, check_engine_schema
from .schema_definition import SCHEMA

logger = logging.getLogger(__name__)


def _configure_connection(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    # Each thread has its own connection: a small private page cache, with reads served from the
    # memory-mapped file the OS shares, keeps a connection to a few hundred KB instead of 2 MB.
    conn.execute("PRAGMA cache_size=-256")
    # mmap is safe on the local data volume; on a network mount an I/O error would be SIGBUS.
    conn.execute("PRAGMA mmap_size=268435456")


#: How long a note made in passing waits for another writer, in ms.
_PASSING_WAIT_MS = 100
# The notes whose last write failed: each is logged once until one is kept.
_unkept: set[str] = set()


def note_in_passing(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Keep *value* under *key* of ``engine_meta`` for a later read, from inside one that answers
    something else: written only where it differs, waiting a moment at most for another writer,
    and never failing the caller. A write that fails is logged once until one succeeds, and is
    tried again at the next call.
    """
    try:
        row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
        if row is not None and row[0] == value:
            return
        (wait,) = conn.execute("PRAGMA busy_timeout").fetchone()
        conn.execute(f"PRAGMA busy_timeout={_PASSING_WAIT_MS}")
        try:
            with write_transaction(conn):
                conn.execute(
                    "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, value)
                )
        finally:
            conn.execute(f"PRAGMA busy_timeout={int(wait)}")
    except sqlite3.Error:
        if key not in _unkept:
            _unkept.add(key)
            logger.warning("db.note_not_kept key=%s", key, exc_info=True)
    else:
        _unkept.discard(key)


@contextlib.contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """One write transaction, or a part of the one the caller has open."""
    if conn.in_transaction:
        yield
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


# The removed migration runner stamped PRAGMA user_version; today's code
# never does, so a database it creates stays at 0. A stamp between 1 and
# 35 means the runner last saw it before the v36 schema and its upgrade
# never ran. These images are the last that still shipped each runner.
_LAST_SCHEMA_VERSION = 36
_LAST_PRE_SQUASH_VERSION = 34
_V36_RUNNER_IMAGE = "rossetv/mediaman:sha-8414ba2fff2979d5da43c5d37c4652057e9eecb6"
_V34_RUNNER_IMAGE = "rossetv/mediaman:sha-7fc9dcbb787b841c02d3ded522f7fbf67f3e41f1"


class SchemaTooOldError(RuntimeError):
    """The database predates schema v36 and this version cannot upgrade it."""


def _refuse_old_schema(db_path: str, version: int) -> None:
    if not 0 < version < _LAST_SCHEMA_VERSION:
        return
    if version < _LAST_PRE_SQUASH_VERSION:
        steps = f"{_V34_RUNNER_IMAGE} and then {_V36_RUNNER_IMAGE}, once each,"
        each, images = "each", "Those images are"
    else:
        steps = f"{_V36_RUNNER_IMAGE} once"
        each, images = "it", "That image is"
    raise SchemaTooOldError(
        f"Database {db_path} is at schema version {version}, older than "
        f"{_LAST_SCHEMA_VERSION}, and this version of mediaman cannot upgrade it. "
        f"It has not been changed. To upgrade it, start {steps} on the same "
        f"data folder, stopping {each} once it has finished starting up, then "
        f"start this version again. {images} built for amd64 only."
    )


def check_schema_version(db_path: str) -> None:
    """Raise ``SchemaTooOldError`` if the file at ``db_path`` is stamped 1-35.

    Also raises ``EngineSchemaChangedError`` where opening it would.

    Opens the file read-only, so nothing is written. A missing file is a
    new install and passes.
    """
    path = Path(db_path)
    if not path.exists():
        return
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        _refuse_old_schema(db_path, version)
        check_engine_schema(conn)
    finally:
        conn.close()


# Columns added to existing tables after the baseline schema. CREATE TABLE IF
# NOT EXISTS leaves an older table as it was, so each is added when missing.
_ADDED_COLUMNS = (
    ("media_items", "tmdb_id", "INTEGER"),
    ("media_items", "tvdb_id", "INTEGER"),
    ("media_items", "tracked_files", "TEXT"),
    ("media_items", "episode_count", "INTEGER"),
    ("media_items", "episode_keys", "TEXT"),
    ("media_items", "year", "INTEGER"),
    ("watch_progress", "seen_at", "TEXT"),
    ("watch_progress", "marked_at", "TEXT"),
    ("suggestions", "backdrop_url", "TEXT"),
    ("scheduled_actions", "removed_files", "TEXT"),
    ("admin_users", "role", "TEXT NOT NULL DEFAULT 'admin'"),
    ("download_notifications", "season_number", "INTEGER"),
    ("download_notifications", "username", "TEXT"),
    ("delete_intents", "confirmed_at", "TEXT"),
    ("delete_intents", "files", "TEXT"),
    ("plex_links", "libraries", "TEXT"),
    ("plex_links", "last_tried_at", "TEXT"),
    ("plex_plays", "library_id", "TEXT"),
    ("suggestions", "adult_checked", "INTEGER"),
    ("user_picks", "adult_checked", "INTEGER"),
    ("pruned_keeps", "tmdb_id", "INTEGER"),
    ("pruned_keeps", "plex_library_id", "INTEGER"),
    ("media_items", "last_tmdb_id", "INTEGER"),
    ("pruned_keeps", "tvdb_id", "INTEGER"),
    ("pruned_keeps", "given_libraries", "TEXT"),
    ("pruned_show_seasons", "tmdb_id", "INTEGER"),
    ("pruned_show_seasons", "tvdb_id", "INTEGER"),
    ("pruned_show_seasons", "plex_library_id", "INTEGER"),
    ("pruned_show_seasons", "given_libraries", "TEXT"),
    ("tvs", "resume_play_id", "TEXT"),
    ("pruned_progress", "tmdb_id", "INTEGER"),
    ("pruned_progress", "tvdb_id", "INTEGER"),
    ("pruned_watches", "last_tmdb_id", "INTEGER"),
    ("media_items", "last_tvdb_id", "INTEGER"),
    ("media_items", "first_listed_at", "TEXT"),
    ("media_items", "unlisted", "INTEGER NOT NULL DEFAULT 0"),
    ("pruned_watches", "last_tvdb_id", "INTEGER"),
    ("pruned_keeps", "given_to", "TEXT"),
    ("pruned_show_seasons", "given_to", "TEXT"),
    ("pruned_keeps", "tracked_files", "TEXT"),
    ("pruned_show_seasons", "tracked_files", "TEXT"),
    ("pruned_watches", "tracked_files", "TEXT"),
    ("admin_users", "ai_history", "INTEGER NOT NULL DEFAULT 1"),
    ("user_pick_runs", "intro", "TEXT"),
    ("admin_sessions", "device_label", "TEXT"),
    ("admin_sessions", "public_id", "TEXT"),
    ("admin_sessions", "remembered", "INTEGER NOT NULL DEFAULT 0"),
    ("admin_sessions", "lax_cookie", "INTEGER NOT NULL DEFAULT 0"),
    ("audit_log", "actor_id", "INTEGER"),
    ("admin_users", "ai_auto_ask", "INTEGER NOT NULL DEFAULT 1"),
    ("admin_users", "audio_lang", "TEXT"),
    ("admin_users", "subtitle_lang", "TEXT"),
    ("admin_users", "tv_auto_skip", "INTEGER NOT NULL DEFAULT 1"),
    ("admin_users", "reduce_loud", "INTEGER NOT NULL DEFAULT 0"),
    ("tvs", "resume_state", "TEXT"),
    ("admin_users", "search_tonight", "INTEGER NOT NULL DEFAULT 1"),
    ("tvs", "viewer_id", "INTEGER REFERENCES admin_users(id) ON DELETE SET NULL"),
    ("tvs", "viewer_gone", "INTEGER NOT NULL DEFAULT 0"),
    ("tvs", "hdr_surround", "INTEGER NOT NULL DEFAULT 1"),
    ("tvs", "adapt_quality", "TEXT"),
    ("tvs", "hevc_off_ua", "TEXT"),
    ("tv_people", "quality", "TEXT"),
    ("eviction_notices", "free_bytes", "INTEGER"),
    ("eviction_facts", "evicted_title", "TEXT"),
    ("eviction_notices", "for_key", "TEXT"),
    ("eviction_notices", "next_bytes", "INTEGER"),
    ("download_notifications", "looking_sent_at", "TEXT"),
    ("download_notifications", "gave_up_at", "TEXT"),
    ("download_notifications", "gave_up_seasons", "TEXT"),
    ("download_notifications", "gave_up_sent_at", "TEXT"),
    ("user_download_requests", "started", "INTEGER NOT NULL DEFAULT 0"),
    ("user_download_requests", "started_seasons", "TEXT"),
    ("user_download_requests", "asked_seasons", "TEXT"),
    # Of a note whose ask the engine may not have taken: the seasons asked, as JSON, null for all.
    ("download_notifications", "unread_ask", "TEXT"),
    # The years of a film's premiere and cinema dates, as "2014,2015"; NULL until a refresh
    # fills it, empty when TMDB has none.
    ("engine_movies", "release_years", "TEXT"),
    ("admin_users", "notify_weekly", "INTEGER"),
    ("admin_users", "notify_ready", "INTEGER NOT NULL DEFAULT 1"),
    ("admin_users", "notify_updates", "INTEGER NOT NULL DEFAULT 1"),
    ("admin_sessions", "email_prompt_done", "INTEGER NOT NULL DEFAULT 0"),
    ("admin_users", "pending_email", "TEXT"),
    ("admin_users", "pending_email_at", "TEXT"),
    ("admin_users", "pending_email_nonce", "TEXT"),
    ("ai_budget_mails", "tries", "INTEGER NOT NULL DEFAULT 0"),
    ("admin_users", "last_active_at", "TEXT"),
    ("user_picks", "fit_score", "INTEGER"),
    ("user_picks", "fit_parts", "TEXT"),
    ("user_picks", "fit_at", "TEXT"),
    ("taste_portraits", "prev_shares", "TEXT"),
    ("taste_portraits", "seen_made_at", "TEXT"),
    ("taste_portraits", "made_by", "TEXT"),
    ("admin_users", "taste_invite_seen_at", "TEXT"),
    ("admin_users", "taste_invite_later_until", "TEXT"),
    # 1 for rules made for single titles, which stay a named set while one library uses them.
    ("engine_quality_profiles", "for_titles", "INTEGER NOT NULL DEFAULT 0"),
    # 1 while rules are as the Quality & Files page made them for a library: only those are
    # deleted when no one uses them any more.
    ("engine_quality_profiles", "page_made", "INTEGER NOT NULL DEFAULT 0"),
    ("engine_indexers", "expires_on", "TEXT"),
    # The nearest of the 30, 14 and 7 day marks mailed, or passed when the date was typed.
    ("engine_indexers", "expiry_notice", "INTEGER"),
    # 1 when the address led to this machine or its network when first asked; NULL until then.
    ("engine_indexers", "inside_address", "INTEGER"),
    # 1 when a person asked for the download, so that fetching its next copy is theirs too.
    ("engine_grabs", "asked", "INTEGER NOT NULL DEFAULT 0"),
    # 1 when a person chose this very release, and so said that it is the title's.
    ("engine_grabs", "picked", "INTEGER NOT NULL DEFAULT 0"),
    # How long each video ran that was refused for its length alone, as JSON: its episodes, the
    # seconds and its size.
    ("engine_grabs", "ran", "TEXT"),
    # 1 when its name left open whether it is the title's, and no person chose it: no title goes
    # for its room.
    ("engine_grabs", "unsure", "INTEGER NOT NULL DEFAULT 0"),
    # Since when its import waits for someone who may only be watching the file it replaces.
    ("engine_grabs", "doubted_since", "TEXT"),
    # The size of the file to import: what a stopped import may take back out of the library.
    ("engine_import_steps", "size_bytes", "INTEGER"),
    # 1 while nothing is to take the file's place by itself: a person stopped a copy of it.
    ("engine_movie_files", "upgrades_stopped", "INTEGER NOT NULL DEFAULT 0"),
    ("engine_episode_files", "upgrades_stopped", "INTEGER NOT NULL DEFAULT 0"),
    # The show of the same name a file turned out to be of, and what is done about it.
    ("engine_episode_files", "other_show", "TEXT"),
    ("engine_episode_files", "other_show_state", "TEXT"),
    ("engine_movie_files", "other_show", "TEXT"),
    ("engine_movie_files", "other_show_state", "TEXT"),
    # Its state from before a person answered: what was known of it, whatever is done about it.
    ("engine_episode_files", "other_show_why", "TEXT"),
    ("engine_movie_files", "other_show_why", "TEXT"),
    # How long the file runs, read once where that may tell two shows of one name apart.
    ("engine_episode_files", "length_seconds", "REAL"),
    # The size and the time of the last change of the file whose length that is.
    ("engine_episode_files", "length_stamp", "TEXT"),
    # The night the episode aired where it was shown, an ISO date and as its releases are named;
    # air_date_utc may be on the day after. NULL when that night is unsure.
    ("engine_episodes", "aired_on", "TEXT"),
    ("download_notifications", "ready_sent_at", "TEXT"),
)

# Not in SCHEMA, which runs before an older table has these columns.
_ADDED_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_media_items_tvdb_id
    ON media_items(COALESCE(tvdb_id, last_tvdb_id));
CREATE INDEX IF NOT EXISTS idx_media_items_tmdb_id
    ON media_items(COALESCE(tmdb_id, last_tmdb_id));
CREATE INDEX IF NOT EXISTS idx_pruned_watches_tvdb_id
    ON pruned_watches(COALESCE(tvdb_id, last_tvdb_id));
CREATE INDEX IF NOT EXISTS idx_pruned_watches_tmdb_id
    ON pruned_watches(COALESCE(tmdb_id, last_tmdb_id));
CREATE UNIQUE INDEX IF NOT EXISTS idx_admin_sessions_public_id
    ON admin_sessions(public_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_actor_id_created
    ON audit_log(actor_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_log_action_created
    ON audit_log(action, created_at);
CREATE INDEX IF NOT EXISTS idx_engine_episode_files_other_show
    ON engine_episode_files(other_show_state) WHERE other_show_state IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS tv_people_viewer_left
AFTER DELETE ON tv_people
BEGIN
    UPDATE tvs SET viewer_id = NULL, viewer_gone = 1
        WHERE id = OLD.tv_id AND viewer_id = OLD.user_id;
END;
"""


def _fill_asks(conn: sqlite3.Connection) -> None:
    """Take over the requests an earlier version noted, but those that do not say which seasons,
    and what was taken back while it ran."""
    conn.execute(
        "INSERT INTO asks (user_id, media_type, tmdb_id, seasons, asked_at)"
        " SELECT user_id, media_type, tmdb_id, COALESCE(asked_seasons, '[-1]'), requested_at"
        " FROM user_download_requests r"
        " WHERE (asked_seasons IS NOT NULL OR media_type = 'movie') AND NOT EXISTS ("
        "SELECT 1 FROM asks a WHERE a.user_id = r.user_id AND a.media_type = r.media_type"
        " AND a.tmdb_id = r.tmdb_id AND a.asked_at >= r.requested_at)"
    )
    conn.execute(
        "UPDATE asks SET ended_at = c.cancelled_at FROM cancelled_requests c"
        " WHERE c.user_id = asks.user_id AND c.media_type = asks.media_type"
        " AND c.tmdb_id = asks.tmdb_id AND c.cancelled_at >= asks.asked_at"
        " AND asks.ended_at IS NULL"
    )


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, column, sql_type in _ADDED_COLUMNS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
            if (table, column) == ("engine_grabs", "asked"):
                # Only a person's press was stored at this priority.
                conn.execute("UPDATE engine_grabs SET asked = 1 WHERE priority = 100")
            if (table, column) == ("download_notifications", "ready_sent_at"):
                # The older version gave a row a stamp of its own just before its mail went: such a
                # row may have been mailed as it ended, so it counts as mailed. Rows that share a
                # stamp were claimed by one check and not mailed yet: they wait again.
                conn.execute(
                    "UPDATE download_notifications SET ready_sent_at = claimed_at"
                    " WHERE notified IN (1, 2) AND gave_up_at IS NULL AND claimed_at IN ("
                    "SELECT claimed_at FROM download_notifications WHERE claimed_at IS NOT NULL"
                    " GROUP BY claimed_at HAVING COUNT(*) = 1)"
                )
                conn.execute(
                    "UPDATE download_notifications SET notified = 0, claimed_at = NULL"
                    " WHERE notified = 2 AND ready_sent_at IS NULL"
                )


def _fill_first_listed(conn: sqlite3.Connection) -> None:
    """Take an item stored without it as first listed when it was last seen.

    At every start: an older version that runs again stores items without it.
    """
    conn.execute(
        "UPDATE media_items SET first_listed_at = last_scanned_at WHERE first_listed_at IS NULL"
    )


def _fill_marked_at(conn: sqlite3.Connection) -> None:
    """Take a row that only holds a mark, stored before marks were dated, as marked when seen."""
    conn.execute(
        "UPDATE watch_progress SET marked_at = seen_at"
        " WHERE marked_at IS NULL AND seen_at IS NOT NULL AND updated_at <= '1971'"
    )


def _fill_session_ids(conn: sqlite3.Connection) -> None:
    """Give each session stored without a public id one, at every start."""
    conn.execute(
        "UPDATE admin_sessions SET public_id = lower(hex(randomblob(16))) WHERE public_id IS NULL"
    )


def _drop_guest_list(conn: sqlite3.Connection) -> None:
    """Drop the old guest list, first turning the weekly email off for each user who never
    chose it and whose address had left that list, since that was what kept it off.

    At every start: an older version that runs again makes the table anew.
    """
    listed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subscribers'"
    ).fetchone()
    if listed is None:
        return
    turned_off = conn.execute(
        "UPDATE admin_users SET notify_weekly = 0"
        " WHERE notify_weekly IS NULL AND email IS NOT NULL AND EXISTS (SELECT 1 FROM subscribers s"
        " WHERE s.email = admin_users.email COLLATE NOCASE AND s.active = 0)"
    ).rowcount
    guests = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
    conn.execute("DROP TABLE subscribers")
    logger.info("db.guest_list_dropped guests=%d weekly_turned_off=%d", guests, turned_off)


#: Tables that only held the bookkeeping of the Sonarr and Radarr clients.
_GONE_TABLES = (
    "activity_samples",
    "arr_search_throttle",
    "arr_searching_since",
    "arr_import_retries",
    "arr_care",
    "arr_partial_stopped",
)


def _drop_gone_tables(conn: sqlite3.Connection) -> None:
    """At every start: an older version that runs again makes them anew."""
    for table in _GONE_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")


def _fill_last_active(conn: sqlite3.Connection) -> None:
    """Give each person stored without the time they last used mediaman the latest of what
    shows it: a session used, a play here, a download asked for or a pick opened."""
    conn.execute(
        "UPDATE admin_users SET last_active_at = (SELECT MAX(t) FROM ("
        " SELECT MAX(COALESCE(s.last_used_at, s.created_at)) AS t FROM admin_sessions s"
        "  WHERE s.username = admin_users.username"
        " UNION ALL SELECT MAX(w.updated_at) FROM watch_progress w"
        "  WHERE w.username = admin_users.username"
        " UNION ALL SELECT MAX(d.requested_at) FROM user_download_requests d"
        "  WHERE d.user_id = admin_users.id"
        " UNION ALL SELECT MAX(o.opened_at) FROM user_picks p"
        "  JOIN user_pick_opens o ON o.pick_id = p.id WHERE p.username = admin_users.username))"
        " WHERE last_active_at IS NULL"
    )


#: ``eviction_meta`` key set by the first start that checked whether setup was already done.
_SETUP_CHECKED_KEY = "setup_finished_checked"
#: What that row's value starts with once use is counted too; a row without it is looked at
#: once more.
_SETUP_CHECK_RULE = "2 "
#: Any of these and an install has been used for more than setting it up.
_IN_USE = (
    "SELECT 1 WHERE (SELECT COUNT(*) FROM admin_users) > 1"
    " OR EXISTS (SELECT 1 FROM watch_progress) OR EXISTS (SELECT 1 FROM user_download_requests)"
    " OR EXISTS (SELECT 1 FROM recent_downloads) OR EXISTS (SELECT 1 FROM engine_grabs)"
    " OR EXISTS (SELECT 1 FROM deleted_media) OR EXISTS (SELECT 1 FROM download_notifications)"
    # Cleanup switched on deletes by itself, so such an install must not be held back.
    " OR EXISTS (SELECT 1 FROM settings WHERE key = 'eviction_mode' AND value = 'on')"
    # So do a setup that can download, a library in the engine and a scan that ran.
    " OR (EXISTS (SELECT 1 FROM engine_indexers) AND EXISTS (SELECT 1 FROM engine_download_clients))"
    " OR EXISTS (SELECT 1 FROM engine_series) OR EXISTS (SELECT 1 FROM engine_movies)"
    " OR EXISTS (SELECT 1 FROM scan_runs WHERE status = 'done')"
)


def _finish_setup_once(conn: sqlite3.Connection) -> None:
    """Mark an install already in use as finished, once, so it is never sent to setup.

    At the first check ever, an install that already has people was set up before setup was
    saved as finished. One checked by an earlier version, which asked only that, is finished
    where it has been used since: its setup's last page may never have been sent. A new
    install restarted part-way through setup keeps going.
    """
    row = conn.execute(
        "SELECT value FROM eviction_meta WHERE key = ?", (_SETUP_CHECKED_KEY,)
    ).fetchone()
    if row is not None and str(row[0]).startswith(_SETUP_CHECK_RULE):
        return
    now = now_iso()
    used = "SELECT 1 FROM admin_users LIMIT 1" if row is None else _IN_USE
    if conn.execute(used).fetchone():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('setup_finished', 'true', 0, ?)",
            (now,),
        )
        logger.info("db.setup_marked_finished")
    conn.execute(
        "INSERT INTO eviction_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_SETUP_CHECKED_KEY, _SETUP_CHECK_RULE + now),
    )


def _note_unnoted_plex_address(conn: sqlite3.Connection) -> None:
    """While no Plex server is noted, keep the address it was first at: a server at another
    address may not be the one the libraries were chosen on."""
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value, encrypted, updated_at)"
        " SELECT 'setup_plex_address', value, 0, ? FROM settings"
        " WHERE key = 'plex_url' AND value != ''"
        " AND NOT EXISTS (SELECT 1 FROM settings WHERE key = 'setup_plex_server')",
        (now_iso(),),
    )


def _take_over_plays(conn: sqlite3.Connection) -> None:
    """Fill played_titles from the plays of a database made before it."""
    rows = conn.execute(
        "SELECT wp.username, CASE WHEN wp.show_rating_key IS NULL THEN 'movie' ELSE 'tv' END,"
        " CASE WHEN wp.show_rating_key IS NULL THEN mi.title"
        " ELSE COALESCE(mi.show_title, mi.title) END,"
        " MAX(mi.tmdb_id), MAX(wp.credited_at)"
        " FROM watch_progress wp JOIN media_items mi ON mi.id = wp.media_item_id"
        " JOIN admin_users u ON u.username = wp.username"
        " WHERE wp.credited_at IS NOT NULL GROUP BY 1, 2, 3"
    ).fetchall()
    if rows:
        conn.executemany(
            "INSERT INTO played_titles (username, media_type, title, tmdb_id, played_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            rows,
        )


def init_db(db_path: str) -> sqlite3.Connection:
    """Initialise the database, creating tables if needed.

    The full schema is applied unconditionally via
    ``CREATE … IF NOT EXISTS``, so the call is idempotent on an
    existing database.

    Raises:
        SchemaTooOldError: The database was last upgraded to a schema
            before v36. Nothing is written to it.
    """
    conn = sqlite3.connect(db_path)
    try:
        # Read before _configure_connection or the DDL, so a refused file is
        # not changed. Read-write, so a leftover rollback journal is replayed.
        _refuse_old_schema(db_path, conn.execute("PRAGMA user_version").fetchone()[0])
        _configure_connection(conn)
        _set_db_path(db_path)
        conn.executescript(SCHEMA)
        apply_engine_schema(conn)
        _add_missing_columns(conn)
        conn.executescript(_ADDED_INDEXES)
        _fill_first_listed(conn)
        _fill_marked_at(conn)
        _fill_session_ids(conn)
        _fill_last_active(conn)
        _take_over_plays(conn)
        _fill_asks(conn)
        _drop_guest_list(conn)
        _drop_gone_tables(conn)
        _finish_setup_once(conn)
        _note_unnoted_plex_address(conn)
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


_thread_local = threading.local()
# Single-process connection registry; mutated only from the bootstrap thread
# at startup and in test tear-down — no lock
# required because there is never concurrent mutation in production code.
_db_path: str | None = None
_owning_thread: int | None = None
_owning_conn: sqlite3.Connection | None = None
# Bumped by reset_connection so a thread still holding a connection from
# before the reset closes it and opens one on the current file.
_worker_generation = 0


def get_db() -> sqlite3.Connection:
    """Return a thread-local connection to the configured DB file.

    Raises:
        RuntimeError: If init_db has not been called and no connection
            has been registered via set_connection.
    """
    if _db_path is None and _owning_conn is None:
        raise RuntimeError("Database not initialised — call init_db first")

    if _owning_thread is not None and threading.get_ident() == _owning_thread:
        if _owning_conn is None:
            raise RuntimeError(
                "set_connection was called with a thread id but no connection — "
                "this is a bug in bootstrap."
            )
        return _owning_conn

    conn: sqlite3.Connection | None = getattr(_thread_local, "conn", None)
    if conn is not None and getattr(_thread_local, "generation", 0) == _worker_generation:
        return conn

    if _db_path is None:
        raise RuntimeError(
            "Cross-thread DB access requires init_db with a file path; "
            "connection was registered without a known path."
        )

    conn = sqlite3.connect(_db_path)
    _configure_connection(conn)
    _thread_local.conn = conn
    _thread_local.closer = _CloseAtThreadEnd(conn)
    _thread_local.generation = _worker_generation
    return conn


class _CloseAtThreadEnd:
    """Closes a worker's connection when its thread-local is dropped.

    A connection is in a reference cycle of its own, so without this it
    stays open after its thread ends until the garbage collector runs.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __del__(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self._conn.close()


def set_connection(conn: sqlite3.Connection) -> None:
    global _owning_conn, _owning_thread
    _owning_conn = conn
    _owning_thread = threading.get_ident()


def reset_connection() -> None:
    """Drop the registered bootstrap connection and per-thread state.

    Tests autouse this between cases so a connection registered by one
    test does not leak into the next (the thread-local is process-wide
    and would otherwise survive across the test boundary). Production
    code must not call this — the only correct lifecycle is one
    init_db per process.
    """
    global _owning_conn, _owning_thread, _db_path, _worker_generation
    _owning_conn = None
    _owning_thread = None
    _db_path = None
    # Drop any lazily-opened thread-local connection too — leaving it
    # in place would let ``get_db()`` return a connection bound to a
    # database file from a previous test.
    conn: sqlite3.Connection | None = getattr(_thread_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error as exc:
            # Test reset must not raise: a connection that won't close
            # (already closed, locked from a prior crash) is the cost of
            # cleaning up; the next test opens a fresh one.
            logger.debug("reset_connection: close() raised %s — ignoring", exc)
        finally:
            _thread_local.conn = None
    # Other threads' connections can only be closed by their own thread.
    _worker_generation += 1


def _set_db_path(path: str) -> None:
    global _db_path
    _db_path = path


def open_thread_connection(db_path: str) -> sqlite3.Connection:
    """Open a new SQLite connection configured for use in a background thread.

    Applies the standard pragmas (WAL mode, busy timeout, foreign keys, row
    factory) via _configure_connection.  The caller owns the returned
    connection and is responsible for closing it.

    Args:
        db_path: Filesystem path to the SQLite database file.

    Returns:
        A fully configured sqlite3.Connection.
    """
    conn = sqlite3.connect(db_path)
    _configure_connection(conn)
    return conn


def close_db() -> None:
    conn: sqlite3.Connection | None = getattr(_thread_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            _thread_local.conn = None


# Heartbeat lease: a running job renews its ``heartbeat_at`` column at
# least once per _JOB_HEARTBEAT_INTERVAL_SECONDS. A row whose
# heartbeat is older than _JOB_HEARTBEAT_STALE_SECONDS is
# considered crashed and no longer blocks new runs.
_JOB_HEARTBEAT_INTERVAL_SECONDS = 60
_JOB_HEARTBEAT_STALE_SECONDS = 5 * 60
assert _JOB_HEARTBEAT_INTERVAL_SECONDS < _JOB_HEARTBEAT_STALE_SECONDS, (
    "heartbeat interval must be shorter than the stale threshold"
)

# Allow-list of job-run table names. Used to guard the internal helpers
# below so a future caller cannot accidentally interpolate
# attacker-controlled strings into the f-strings (B608 false positive).
_JOB_RUN_TABLES = frozenset({"scan_runs"})


def _check_job_table(table: str) -> None:
    if table not in _JOB_RUN_TABLES:
        raise ValueError(f"Unknown job-run table: {table!r}")


def _get_job_owner_id() -> str:
    """Return a per-process id used to attribute job-run rows.

    Uses the OS PID — strictly informational; we never compare owners
    when deciding whether to start a new run because the heartbeat is
    already an unforgeable liveness signal.
    """
    try:
        host = socket.gethostname()
    except OSError:
        host = "unknown"
    return f"{host}:{os.getpid()}"


def _is_job_running(conn: sqlite3.Connection, table: str) -> bool:
    """Return True if a run row for *table* still has a live heartbeat.

    A row counts as alive when ``finished_at`` is unset and
    ``heartbeat_at`` is within the stale window. Crashed rows fall out
    so a new run can start cleanly.
    """
    _check_job_table(table)
    cutoff = (now_utc() - timedelta(seconds=_JOB_HEARTBEAT_STALE_SECONDS)).isoformat()
    row = conn.execute(
        f"SELECT id FROM {table} WHERE finished_at IS NULL AND heartbeat_at > ? LIMIT 1",
        (cutoff,),
    ).fetchone()
    return row is not None


def _start_job_run(conn: sqlite3.Connection, table: str) -> int | None:
    """Insert a new 'running' row in *table* and return its id.

    Stamps ``owner_id`` and ``heartbeat_at`` so subsequent
    heartbeat_job_run calls keep the row visible as live.

    Precondition: *conn* must not already have an open transaction.
    This function issues ``BEGIN IMMEDIATE`` directly; calling it inside
    an existing transaction raises ``sqlite3.OperationalError`` and leaves
    the outer transaction in an undefined state.
    """
    _check_job_table(table)
    # ``BEGIN IMMEDIATE`` obtains a reserved write lock upfront, preventing
    # SQLITE_BUSY when the INSERT races with another writer.  The ``with conn:``
    # context manager issues a deferred ``BEGIN`` instead, which does not
    # guarantee the write lock until the first write statement — a second
    # concurrent writer can acquire its own deferred lock and cause a collision.
    conn.execute("BEGIN IMMEDIATE")
    try:
        if _is_job_running(conn, table):
            conn.execute("ROLLBACK")
            return None
        now = now_iso()
        owner = _get_job_owner_id()
        cursor = conn.execute(
            f"INSERT INTO {table} "
            "(started_at, status, owner_id, heartbeat_at) "
            "VALUES (?, 'running', ?, ?)",
            (now, owner, now),
        )
        run_id = cursor.lastrowid
        conn.execute("COMMIT")
        return run_id
    except sqlite3.Error:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise


def _finish_job_run(
    conn: sqlite3.Connection,
    table: str,
    run_id: int,
    status: str,
    error: str | None = None,
) -> None:
    """Mark *run_id* in *table* as finished with the given *status*."""
    _check_job_table(table)
    now = now_iso()
    conn.execute(
        f"UPDATE {table} SET finished_at=?, status=?, error=?, heartbeat_at=? WHERE id=?",
        (now, status, error, now, run_id),
    )
    conn.commit()


def _heartbeat_job_run(conn: sqlite3.Connection, table: str, run_id: int) -> None:
    """Stamp ``heartbeat_at`` for *run_id* with the current UTC time.

    Long-running scans should call this periodically (every minute is
    enough — see _JOB_HEARTBEAT_INTERVAL_SECONDS) so a sibling
    invocation does not mistake the run for crashed and start an
    overlapping job. Best-effort: a transient lock failure is logged
    but not propagated.
    """
    _check_job_table(table)
    try:
        conn.execute(
            f"UPDATE {table} SET heartbeat_at=? WHERE id=? AND finished_at IS NULL",
            (now_iso(), run_id),
        )
        conn.commit()
    except sqlite3.Error:
        logger.warning("job heartbeat failed table=%s id=%s", table, run_id, exc_info=True)


def is_scan_running(conn: sqlite3.Connection) -> bool:
    return _is_job_running(conn, "scan_runs")


def start_scan_run(conn: sqlite3.Connection) -> int | None:
    """Begin a scan run. Returns the run id or None if one is already active.

    Must not be called inside an existing transaction — see _start_job_run.
    """
    return _start_job_run(conn, "scan_runs")


def finish_scan_run(
    conn: sqlite3.Connection,
    run_id: int,
    status: str,
    error: str | None = None,
) -> None:
    """Complete a scan run row."""
    _finish_job_run(conn, "scan_runs", run_id, status, error)


def heartbeat_scan_run(conn: sqlite3.Connection, run_id: int) -> None:
    """Renew a scan run's heartbeat so the lease stays live."""
    _heartbeat_job_run(conn, "scan_runs", run_id)
