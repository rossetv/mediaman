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
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

from mediaman.shared.time import now_iso

from .engine_schema import ENGINE_SCHEMA, add_default_profiles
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


# The version PRAGMA user_version holds. Raise it with each change to a table that exists, and
# write the step that makes it in _step_up.
SCHEMA_VERSION = 39

# The last images that open a database of each age, and bring it on to what the next one opens:
# below version 34, below 36, and at 36 or never stamped but without its newest columns.
_V34_IMAGE = "rossetv/mediaman:sha-7fc9dcbb787b841c02d3ded522f7fbf67f3e41f1"
_V36_IMAGE = "rossetv/mediaman:sha-8414ba2fff2979d5da43c5d37c4652057e9eecb6"
_LAST_V36_IMAGE = "ghcr.io/rossetv/mediaman:sha-04ad695443fb463900d94810cfba16f024f056d9"
# Columns came to version 36 without a new number, at a start and in one order: a database with
# these, one of a new table and the last of the added ones, has them all.
_NEWEST_V36_COLUMNS = {("asks", "ended_at"), ("download_notifications", "ready_sent_at")}


class SchemaTooOldError(RuntimeError):
    """The database is too old for this version to step up."""


def _columns(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT m.name, c.name FROM sqlite_master m JOIN pragma_table_info(m.name) c"
        " WHERE m.type = 'table'"
    )
    return {(table, column) for table, column in rows}


def _refuse_old_schema(conn: sqlite3.Connection, db_path: str) -> None:
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    if version >= 37:
        return
    if version in (0, 36):
        stored = _columns(conn)
        if not stored or stored >= _NEWEST_V36_COLUMNS:
            return
    images = [_LAST_V36_IMAGE]
    if 0 < version < 36:
        images.insert(0, _V36_IMAGE)
    if 0 < version < 34:
        images.insert(0, _V34_IMAGE)
    raise SchemaTooOldError(
        f"Database {db_path} (schema version {version}) was last used by a mediaman too old for"
        " this version to upgrade from. It has not been changed. To upgrade it, start"
        f" {', then '.join(images)} on the same data folder, stopping"
        f" {'each' if len(images) > 1 else 'it'} once it has finished starting up, then start this"
        " version again."
        + (" The rossetv/mediaman images are for amd64 only." if len(images) > 1 else "")
    )


def check_schema_version(db_path: str) -> None:
    """Raise ``SchemaTooOldError`` where ``init_db`` would refuse the file at ``db_path``.

    Opens the file read-only, so nothing is written. A missing file is a
    new install and passes.
    """
    path = Path(db_path)
    if not path.exists():
        return
    with contextlib.closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    ) as conn:
        _refuse_old_schema(conn, db_path)


#: Tables nothing uses any more; a table comes before the one it refers to.
_GONE_TABLES = (
    "activity_samples",
    "arr_search_throttle",
    "arr_searching_since",
    "arr_import_retries",
    "arr_care",
    "arr_partial_stopped",
    "pending_unmonitors",
    "recent_downloads",
    "refresh_runs",
    "newsletter_deliveries",
    "show_move_files",
    "show_moves",
    "engine_shadow_decisions",
)


def _drop_gone_tables(conn: sqlite3.Connection) -> None:
    """At every start: an older version that runs again makes them anew."""
    for table in _GONE_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")


# What nothing uses of the tables that stay, dropped by the step to version 37.
_V37_INDEXES = (
    # Each is the start of another index.
    "idx_scheduled_actions_token",
    "idx_audit_log_action",
    "idx_user_picks_user_batch",
    "idx_engine_title_aliases_title",
    # No query looks anything up by these.
    "idx_admin_sessions_expires",
    "idx_engine_wanted_attempts_next",
    "idx_engine_plex_scans_requested_at",
    "idx_engine_events_title",
    # A column with an index cannot be dropped.
    "idx_engine_series_added_by",
    "idx_engine_movies_added_by",
)
_V37_COLUMNS = (
    ("media_items", "sonarr_id"),
    ("media_items", "radarr_id"),
    ("tvs", "udn"),
    ("title_swaps", "command_id"),
    ("title_swap_marks", "sent"),
    ("title_swap_marks", "sent_at"),
    ("scan_runs", "error"),
    ("scan_runs", "owner_id"),
    ("scan_runs", "heartbeat_at"),
    ("delete_intents", "target_kind"),
    ("engine_series", "sort_title"),
    ("engine_series", "added_by"),
    ("engine_seasons", "evicted_by_audit_id"),
    ("engine_movies", "sort_title"),
    ("engine_movies", "added_by"),
    ("engine_movies", "evicted_by_audit_id"),
    ("engine_episodes", "numbering_review"),
    ("engine_episodes", "review_set_by_refresh"),
    ("engine_episodes", "source_season"),
    ("engine_episodes", "source_episode"),
    # Only in a database that ran one of the builds that had them.
    ("engine_grabs", "in_doubt"),
    ("engine_grabs", "used"),
    ("engine_grabs", "kept_file"),
)
_V37_ROWS = (
    "DELETE FROM settings WHERE key IN ('tmdb_api_key', 'plex_public_url',"
    " 'openai_web_search_enabled', 'gone_libraries', 'nzbget_password')",
    "DELETE FROM eviction_meta WHERE key = 'setup_finished_checked'",
    # Without its schema_version an older version refuses to open the database, rather than
    # fail on the columns it misses.
    "DELETE FROM engine_meta WHERE key IN ('client_categories_in_use', 'schema_version')",
)


# What nothing uses, dropped by the step to version 39.
_V39_COLUMNS = (
    ("engine_wanted_attempts", "next_search_at"),
    ("engine_episode_files", "length_stamp"),
    ("download_notifications", "gave_up_sent_at"),
    ("scheduled_actions", "token_hash"),
)
_V39_ROWS = (
    "DELETE FROM eviction_meta WHERE key = 'upgrade_done'",
    "DELETE FROM engine_meta WHERE key = 'give_ups_recounted'",
)


def _step_up(conn: sqlite3.Connection) -> None:
    """Bring a database at version 36, 37 or 38, or a new one, to SCHEMA_VERSION, in the caller's
    transaction: a start cut short leaves it as it was, and the next one does it again."""
    # Read again under the write lock: another process may have done it meanwhile.
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    if version >= SCHEMA_VERSION:
        return
    if version < 37:
        _step_to_37(conn)
    if version < 38:
        _step_to_38(conn)
    _step_to_39(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _step_to_37(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TRIGGER IF EXISTS tv_people_handed_over")
    for index in _V37_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {index}")
    stored = _columns(conn)
    for table, column in _V37_COLUMNS:
        if (table, column) in stored:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    for statement in _V37_ROWS:
        conn.execute(statement)
    # Deletions booked by date, from before titles were only evicted for room: where one is due,
    # evicting a title from the same folder would take its files along, which nobody chose now.
    called_off = conn.execute(
        "DELETE FROM scheduled_actions WHERE action = 'scheduled_deletion' AND NOT EXISTS"
        " (SELECT 1 FROM eviction_meta WHERE key = 'evicting:' || scheduled_actions.id)"
    ).rowcount
    # What an older version held a download for may be nothing this one settles, and room could be
    # made for it: each ends, is cleaned up after, and what it was for is searched for again.
    conn.execute(
        "UPDATE engine_grab_items SET active = 0"
        " WHERE grab_id IN (SELECT id FROM engine_grabs WHERE state = 'held')"
    )
    given_up = conn.execute(
        "UPDATE engine_grabs SET state = 'failed', our_fault = 0, state_since = ?1,"
        " updated_at = ?1 WHERE state = 'held'",
        (now_iso(),),
    ).rowcount
    logger.info(
        "db.stepped_up version=37 deletions_called_off=%d downloads_given_up=%d",
        called_off,
        given_up,
    )


def _step_to_38(conn: sqlite3.Connection) -> None:
    """What a new file replaced is written on the old file's row. Imports kept it in steps of their
    own after the record: what those had still to delete is written there, and the steps end. All
    but the new columns can go once no database is older."""
    stored = _columns(conn)
    for files, items in (
        ("engine_movie_files", "engine_movies"),
        ("engine_episode_files", "engine_episodes"),
    ):
        if (files, "replaced_by") not in stored:
            conn.execute(f"ALTER TABLE {files} ADD COLUMN replaced_by INTEGER")
        # A step without a target deletes one more old file of the one p with it, whose new file is
        # recorded once there is a row of it, or the step says so.
        conn.execute(
            f"UPDATE {files} SET replaced_by = COALESCE(was.new, 0),"
            " relative_path = COALESCE(was.aside, relative_path) FROM ("
            "SELECT s.old_file_id AS old, n.id AS new, substr(s.temp_path,"
            " length(p.target_path) - length(n.relative_path) + 1) AS aside"
            " FROM engine_import_steps s"
            " JOIN engine_grabs g ON g.id = s.grab_id AND (g.kind = 'movie') = ?"
            " JOIN engine_import_steps p ON p.grab_id = s.grab_id AND p.step != 'failed'"
            " AND p.source_path = s.source_path AND p.target_path IS NOT NULL"
            f" LEFT JOIN {files} n ON n.imported_from_grab_id = g.id"
            " AND substr(p.target_path, -length(n.relative_path) - 1) = '/' || n.relative_path"
            " WHERE s.step != 'failed'"
            " AND (n.id IS NOT NULL OR p.step IN ('recorded', 'old_removed', 'done'))) was"
            " WHERE id = was.old AND id IS NOT was.new"
            f" AND id NOT IN (SELECT file_id FROM {items} WHERE file_id IS NOT NULL)",
            (items == "engine_movies",),
        )
    conn.execute("DELETE FROM engine_import_steps WHERE target_path IS NULL")
    conn.execute(
        "UPDATE engine_import_steps SET step = 'done' WHERE step IN ('recorded', 'old_removed')"
    )


def _step_to_39(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS keep_tokens_used")
    # A column with an index cannot be dropped.
    conn.execute("DROP INDEX IF EXISTS idx_scheduled_actions_token_hash")
    stored = _columns(conn)
    for table, column in _V39_COLUMNS:
        if (table, column) in stored:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    for statement in _V39_ROWS:
        conn.execute(statement)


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


def init_db(db_path: str) -> sqlite3.Connection:
    """Open the database, creating it if needed and stepping it up from version 36, 37 or 38.

    The full schema is run on every open via ``CREATE … IF NOT EXISTS``, so the
    call is idempotent on an existing database.

    Raises:
        SchemaTooOldError: The database is older than this version can step up.
            Nothing is written to it.
    """
    conn = sqlite3.connect(db_path)
    try:
        # Read before _configure_connection or the DDL, so a refused file is
        # not changed. Read-write, so a leftover rollback journal is replayed.
        _refuse_old_schema(conn, db_path)
        _configure_connection(conn)
        _set_db_path(db_path)
        # All of it or nothing: a new database cut short would be refused as one lacking tables.
        conn.executescript(f"BEGIN IMMEDIATE;{SCHEMA}{ENGINE_SCHEMA}COMMIT;")
        with write_transaction(conn):
            _drop_gone_tables(conn)
            _step_up(conn)
            _note_unnoted_plex_address(conn)
            add_default_profiles(conn)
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


# The app is one process, so memory says whether a scan runs; its row only records it.
_scan_start_lock = threading.Lock()
_running_scan: int | None = None


def is_scan_running() -> bool:
    return _running_scan is not None


def release_scan_run(run_id: int) -> None:
    """Stop counting *run_id* as running; does nothing if another run is the running one."""
    global _running_scan
    if _running_scan == run_id:
        _running_scan = None


def _close_open_rows(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "UPDATE scan_runs SET finished_at=?, status='error' WHERE finished_at IS NULL", (now_iso(),)
    ).rowcount


def start_scan_run(conn: sqlite3.Connection) -> int | None:
    """Begin a scan run. Returns the run id, or None if one is already running."""
    global _running_scan
    with _scan_start_lock:
        if is_scan_running():
            return None
        with conn:
            if _close_open_rows(conn):
                logger.warning("scan.interrupted_run_closed")
            cursor = conn.execute(
                "INSERT INTO scan_runs (started_at, status) VALUES (?, 'running')", (now_iso(),)
            )
        _running_scan = cursor.lastrowid
        return cursor.lastrowid


def finish_scan_run(conn: sqlite3.Connection, run_id: int, status: str) -> None:
    """Complete a scan run row. The run counts as over even if that cannot be written."""
    try:
        with conn:
            conn.execute(
                "UPDATE scan_runs SET finished_at=?, status=? WHERE id=?",
                (now_iso(), status, run_id),
            )
    finally:
        release_scan_run(run_id)


def close_open_scan_runs(conn: sqlite3.Connection) -> None:
    """Close the runs a stopped app left open. Only for the app's start: it would close a
    running scan's row too."""
    global _running_scan
    _running_scan = None
    with conn:
        _close_open_rows(conn)
