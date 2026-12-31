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


# The version PRAGMA user_version holds. To change a table that exists: raise it, have init_db
# step a database of the version before up to it, and let _refuse_old_schema pass that one too.
SCHEMA_VERSION = 42
# The oldest version init_db steps up from.
_STEPS_FROM = 39

# The last images that open a database of each age, and bring it on to what the next one opens:
# below version 34, below 36, at 36 or never stamped, and below 39.
_V34_IMAGE = "rossetv/mediaman:sha-7fc9dcbb787b841c02d3ded522f7fbf67f3e41f1"
_V36_IMAGE = "rossetv/mediaman:sha-8414ba2fff2979d5da43c5d37c4652057e9eecb6"
_LAST_V36_IMAGE = "ghcr.io/rossetv/mediaman:sha-04ad695443fb463900d94810cfba16f024f056d9"
_V39_IMAGE = "ghcr.io/rossetv/mediaman:sha-35b3bffcbf6f68c10c37aa41e4b85c6c1e2d2ccb"


class SchemaTooOldError(RuntimeError):
    """The database is too old for this version to open."""


def _refuse_old_schema(conn: sqlite3.Connection, db_path: str) -> int:
    """The stored version; 0 only for a new or empty database."""
    # One statement: another process may be creating the database at this moment.
    version, has_tables = conn.execute(
        "SELECT user_version, EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table')"
        " FROM pragma_user_version"
    ).fetchone()
    if version >= _STEPS_FROM or (version == 0 and not has_tables):
        return int(version)
    images = [_V39_IMAGE]
    if version <= 36:
        images.insert(0, _LAST_V36_IMAGE)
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
        + (" The rossetv/mediaman images are for amd64 only." if 0 < version < 36 else "")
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


def _step_to_40(conn: sqlite3.Connection) -> None:
    """Add the sign-in columns and end every browser sign-in, once.

    Plain deletes: TVs and Claude connections stay as they are.
    """
    with write_transaction(conn):
        # Read again under the lock: another process may have stepped it since.
        if conn.execute("PRAGMA user_version").fetchone()[0] != _STEPS_FROM:
            return
        conn.execute("ALTER TABLE admin_sessions ADD COLUMN stage TEXT NOT NULL DEFAULT 'old'")
        conn.execute("ALTER TABLE admin_sessions ADD COLUMN passkey_id INTEGER")
        conn.execute(
            "ALTER TABLE reauth_tickets ADD COLUMN method TEXT NOT NULL DEFAULT 'password'"
        )
        conn.execute("DELETE FROM admin_sessions")
        conn.execute("DELETE FROM reauth_tickets")
        conn.execute("PRAGMA user_version = 40")


def _step_to_41(conn: sqlite3.Connection) -> None:
    """Add who may ask for titles: everyone there already may."""
    with write_transaction(conn):
        if conn.execute("PRAGMA user_version").fetchone()[0] != 40:
            return
        conn.execute("ALTER TABLE admin_users ADD COLUMN may_ask INTEGER NOT NULL DEFAULT 1")
        conn.execute("PRAGMA user_version = 41")


# What version 42 adds to tables there already, each NULL in the rows there are.
_COLUMNS_42 = (
    ("engine_root_folders", "disk_id", "INTEGER REFERENCES engine_disks(id) ON DELETE SET NULL"),
    ("engine_root_folders", "plex_library_id", "TEXT"),
    ("engine_root_folders", "category", "TEXT"),
    ("engine_root_folders", "plex_path", "TEXT"),
    ("engine_movie_files", "root_folder_id", "INTEGER REFERENCES engine_root_folders(id)"),
    ("engine_movie_files", "folder", "TEXT"),
    ("engine_episode_files", "root_folder_id", "INTEGER REFERENCES engine_root_folders(id)"),
    ("engine_episode_files", "folder", "TEXT"),
    (
        "engine_grabs",
        "root_folder_id",
        "INTEGER REFERENCES engine_root_folders(id) ON DELETE SET NULL",
    ),
)


def _step_to_42(conn: sqlite3.Connection) -> None:
    """Add what lets a library's titles lie on several disks."""
    with write_transaction(conn):
        if conn.execute("PRAGMA user_version").fetchone()[0] != 41:
            return
        for table, column, declared in _COLUMNS_42:
            there = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            # A table not there yet is made whole by the schema's script.
            if there and column not in there:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declared}")
        conn.execute("PRAGMA user_version = 42")


def init_db(db_path: str) -> sqlite3.Connection:
    """Open the database, creating it if needed.

    The full schema is run on every open via ``CREATE … IF NOT EXISTS``, so the
    call is idempotent on an existing database.

    Raises:
        SchemaTooOldError: The database is older than this version can open.
            Nothing is written to it.
    """
    conn = sqlite3.connect(db_path)
    try:
        # Read before _configure_connection or the DDL, so a refused file is
        # not changed. Read-write, so a leftover rollback journal is replayed.
        version = _refuse_old_schema(conn, db_path)
        _configure_connection(conn)
        _set_db_path(db_path)
        # Before the schema's script, which expects the columns this adds.
        if version == _STEPS_FROM:
            _step_to_40(conn)
        if version in (_STEPS_FROM, 40):
            _step_to_41(conn)
        if version in (_STEPS_FROM, 40, 41):
            _step_to_42(conn)
        # A new database gets its stamp with its tables: tables without one are refused.
        stamp = f"PRAGMA user_version = {SCHEMA_VERSION};" if version == 0 else ""
        conn.executescript(f"BEGIN IMMEDIATE;{SCHEMA}{ENGINE_SCHEMA}{stamp}COMMIT;")
        with write_transaction(conn):
            # Made by an older image run since, with no stage: a plain delete, as above.
            conn.execute("DELETE FROM admin_sessions WHERE stage = 'old'")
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
