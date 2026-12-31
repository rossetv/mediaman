"""init_db refuses a database too old for it to open, naming the images to start first."""

from __future__ import annotations

import re
import sqlite3

import pytest

from mediaman.platform.db import connection
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

# In the order an old database has to go through them.
_V34_IMAGE = "rossetv/mediaman:sha-7fc9dcbb787b841c02d3ded522f7fbf67f3e41f1"
_V36_IMAGE = "rossetv/mediaman:sha-8414ba2fff2979d5da43c5d37c4652057e9eecb6"
_LAST_V36_IMAGE = "ghcr.io/rossetv/mediaman:sha-04ad695443fb463900d94810cfba16f024f056d9"
_V39_IMAGE = "ghcr.io/rossetv/mediaman:sha-35b3bffcbf6f68c10c37aa41e4b85c6c1e2d2ccb"


def _stamped_db(path, version: int) -> None:
    """A database that lacks nearly all of today's tables."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE admin_users (id INTEGER PRIMARY KEY, username TEXT)")
    conn.execute("INSERT INTO admin_users (username) VALUES ('admin')")
    conn.execute(f"PRAGMA user_version={version}")
    conn.commit()
    conn.close()


@pytest.mark.parametrize(
    ("version", "images"),
    [
        (1, [_V34_IMAGE, _V36_IMAGE, _LAST_V36_IMAGE, _V39_IMAGE]),
        (33, [_V34_IMAGE, _V36_IMAGE, _LAST_V36_IMAGE, _V39_IMAGE]),
        (34, [_V36_IMAGE, _LAST_V36_IMAGE, _V39_IMAGE]),
        (35, [_V36_IMAGE, _LAST_V36_IMAGE, _V39_IMAGE]),
        (36, [_LAST_V36_IMAGE, _V39_IMAGE]),
        (37, [_V39_IMAGE]),
        (38, [_V39_IMAGE]),
        # Never stamped, and not empty.
        (0, [_LAST_V36_IMAGE, _V39_IMAGE]),
    ],
)
def test_an_old_database_is_refused_and_left_untouched(db_path, version, images):
    _stamped_db(db_path, version)
    before = db_path.read_bytes()

    with pytest.raises(connection.SchemaTooOldError) as excinfo:
        connection.init_db(str(db_path))

    message = str(excinfo.value)
    assert f"version {version}" in message
    assert "has not been changed" in message
    assert re.findall(r"\S+:sha-\w+", message) == images
    with pytest.raises(connection.SchemaTooOldError):
        connection.check_schema_version(str(db_path))
    assert db_path.read_bytes() == before
    assert sorted(p.name for p in db_path.parent.iterdir()) == ["mediaman.db"]


def test_an_empty_file_bootstraps(db_path):
    db_path.touch()

    conn = connection.init_db(str(db_path))

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"admin_users", "settings", "media_items"} <= tables
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 42


def test_a_first_start_cut_short_after_the_tables_opens_at_the_next(db_path, monkeypatch):
    def fail() -> str:
        raise OSError("disk full")

    monkeypatch.setattr(connection, "now_iso", fail)
    with pytest.raises(OSError, match="disk full"):
        connection.init_db(str(db_path))
    monkeypatch.undo()

    connection.init_db(str(db_path))


def test_a_database_of_a_later_version_opens_and_keeps_its_stamp(db_path):
    conn = connection.init_db(str(db_path))
    conn.execute(f"PRAGMA user_version = {connection.SCHEMA_VERSION + 1}")
    conn.close()

    connection.check_schema_version(str(db_path))
    conn = connection.init_db(str(db_path))

    assert conn.execute("PRAGMA user_version").fetchone()[0] == connection.SCHEMA_VERSION + 1


def test_check_schema_version_ignores_a_missing_file_and_creates_nothing(db_path):
    connection.check_schema_version(str(db_path))

    assert not db_path.exists()


def test_check_schema_version_refuses_an_old_wal_database_without_changing_it(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (x)")
    conn.execute("PRAGMA user_version=35")
    conn.commit()
    conn.close()
    before = db_path.read_bytes()

    with pytest.raises(connection.SchemaTooOldError, match="version 35"):
        connection.check_schema_version(str(db_path))

    # SQLite may leave empty -wal/-shm files beside a WAL database it reads.
    assert db_path.read_bytes() == before


def _hot_journal_db(path, version: int) -> None:
    """Leave ``path`` as a crash would: a rollback-mode file with a hot -journal."""
    src = path.parent / "src.db"
    if version == connection.SCHEMA_VERSION:
        sqlite3.connect(src).executescript(connection.SCHEMA + connection.ENGINE_SCHEMA).close()
    conn = sqlite3.connect(src, isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("CREATE TABLE IF NOT EXISTS admin_users (username, password_hash, created_at)")
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', '', '')"
    )
    conn.execute(f"PRAGMA user_version={version}")
    conn.execute("PRAGMA cache_size=1")
    conn.execute("BEGIN")
    conn.execute("CREATE TABLE junk (x)")
    conn.executemany("INSERT INTO junk VALUES (?)", [("x" * 500,)] * 2000)
    conn.execute("UPDATE admin_users SET username='changed'")
    path.write_bytes(src.read_bytes())
    (path.parent / f"{path.name}-journal").write_bytes(
        (path.parent / "src.db-journal").read_bytes()
    )
    conn.close()


def test_a_current_database_with_a_hot_journal_opens(db_path):
    _hot_journal_db(db_path, connection.SCHEMA_VERSION)
    assert (db_path.parent / f"{db_path.name}-journal").stat().st_size > 0

    conn = connection.init_db(str(db_path))

    assert conn.execute("SELECT username FROM admin_users").fetchone()[0] == "admin"


def test_a_version_35_database_with_a_hot_journal_is_still_refused(db_path):
    _hot_journal_db(db_path, 35)

    with pytest.raises(connection.SchemaTooOldError, match="version 35"):
        connection.init_db(str(db_path))


_PAST_39 = (
    "passkeys",
    "sign_in_security",
    "recovery_codes",
    "auth_challenges",
    "sign_in_steps",
    "claude_windows",
)
# What an upgrade must leave as it was, and what it ends.
_KEPT = ("admin_users", "tvs", "tv_people", "mcp_connections", "oauth_access_tokens")
_ENDED = ("admin_sessions", "reauth_tickets")

# Those two tables as version 39 made them. SQLite keeps this text, comments and all, and the
# upgrade adds its columns to it. Written out because some older SQLite answers "incomplete
# input" to dropping those columns from today's tables.
_V39_SIGN_IN_TABLES = """
DROP TABLE admin_sessions;
DROP TABLE reauth_tickets;

CREATE TABLE admin_sessions (
    -- token is the primary key and holds the same SHA-256 as token_hash;
    -- lookups read token_hash. The raw session token is never stored.
    token TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    token_hash TEXT,
    last_used_at TEXT,
    fingerprint TEXT,
    issued_ip TEXT,
    device_label TEXT,
    -- Names the session to its owner without its token; random, never derived from it.
    public_id TEXT,
    -- 1 when its owner ticked Keep me signed in: a longer life, and no tie to the network.
    remembered INTEGER NOT NULL DEFAULT 0,
    -- 0 for a session whose cookie was issued SameSite=Strict, which its browser still holds.
    lax_cookie INTEGER NOT NULL DEFAULT 0,
    -- 1 once its owner answered the add-your-email prompt in this session, either way.
    email_prompt_done INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE reauth_tickets (
    session_token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""


def _v39_database(db_path) -> None:
    """A version 39 database with someone signed in, a paired TV and a connected Claude."""
    conn = connection.init_db(str(db_path))
    conn.executescript(
        "DROP TRIGGER sign_in_steps_end_with_password;"
        + "".join(f"DROP TABLE {table};" for table in _PAST_39)
        + _V39_SIGN_IN_TABLES
        + "ALTER TABLE admin_users DROP COLUMN may_ask;"
        "PRAGMA user_version = 39;"
        "INSERT INTO admin_users (id, username, password_hash, created_at)"
        " VALUES (1, 'amy', 'x', '2026-01-01');"
        "INSERT INTO tvs (id, owner_id, kind, name, token_hash, created_at)"
        " VALUES (1, 1, 'page', 'Lounge', 'tv-hash', '2026-01-01');"
        "INSERT INTO mcp_connections (id, public_id, user_id, client_id, display_name,"
        " created_at, refresh_hash, refresh_expires)"
        " VALUES (1, 'claude', 1, 'client', 'Claude', '2026-01-01', 'refresh', '2099-01-01');"
        "INSERT INTO oauth_access_tokens (token_hash, connection_id, expires_at)"
        " VALUES ('access', 1, '2099-01-01');"
        "INSERT INTO reauth_tickets (session_token_hash, username, granted_at, expires_at)"
        " VALUES ('session', 'amy', '2026-01-01', '2099-01-01');"
    )
    _sign_in_as_an_older_image_does(conn, "session")
    conn.close()


def _sign_in_as_an_older_image_does(conn, token_hash: str) -> None:
    conn.execute(
        "INSERT INTO admin_sessions (token, token_hash, username, created_at, expires_at)"
        " VALUES (?, ?, 'amy', '2026-01-01', '2099-01-01')",
        (token_hash, token_hash),
    )
    conn.commit()


def _counts(conn, tables) -> list[int]:
    return [conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables]


def test_the_upgrade_ends_browser_sign_ins_and_leaves_tvs_and_claude(db_path):
    _v39_database(db_path)
    connection.check_schema_version(str(db_path))

    conn = connection.init_db(str(db_path))

    assert conn.execute("PRAGMA user_version").fetchone()[0] == 42
    assert _counts(conn, _ENDED) == [0, 0]
    assert _counts(conn, _KEPT) == [1, 1, 1, 1, 1]
    assert [r[0] for r in conn.execute("SELECT may_ask FROM admin_users")] == [1]


def test_a_later_start_ends_no_sign_in(db_path):
    _v39_database(db_path)
    conn = connection.init_db(str(db_path))
    conn.execute(
        "INSERT INTO admin_sessions (token, token_hash, username, created_at, expires_at, stage)"
        " VALUES ('new', 'new', 'amy', '2026-01-01', '2099-01-01', 'full')"
    )
    conn.execute(
        "INSERT INTO reauth_tickets (session_token_hash, username, granted_at, expires_at)"
        " VALUES ('new', 'amy', '2026-01-01', '2099-01-01')"
    )
    conn.commit()
    conn.close()

    conn = connection.init_db(str(db_path))

    assert _counts(conn, _ENDED) == [1, 1]


def test_a_sign_in_made_by_an_older_image_ends_at_the_next_start(db_path):
    _v39_database(db_path)
    conn = connection.init_db(str(db_path))
    conn.execute(
        "INSERT INTO admin_sessions (token, token_hash, username, created_at, expires_at, stage)"
        " VALUES ('new', 'new', 'amy', '2026-01-01', '2099-01-01', 'enrol')"
    )
    _sign_in_as_an_older_image_does(conn, "older")
    conn.close()

    conn = connection.init_db(str(db_path))

    assert [r[0] for r in conn.execute("SELECT token_hash FROM admin_sessions")] == ["new"]
    assert _counts(conn, _KEPT) == [1, 1, 1, 1, 1]


def test_the_step_changes_nothing_on_a_database_another_start_has_stepped(db_path):
    _v39_database(db_path)
    conn = connection.init_db(str(db_path))
    _sign_in_as_an_older_image_does(conn, "since")

    connection._step_to_40(conn)
    connection._step_to_41(conn)

    assert _counts(conn, ("admin_sessions",)) == [1]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 42


def _v40_database(db_path) -> None:
    """A version 40 database with a browser signed in and a confirm-it's-you ticket."""
    conn = connection.init_db(str(db_path))
    conn.executescript(
        "ALTER TABLE admin_users DROP COLUMN may_ask;"
        "PRAGMA user_version = 40;"
        "INSERT INTO admin_users (id, username, password_hash, created_at)"
        " VALUES (1, 'amy', 'x', '2026-01-01');"
        "INSERT INTO admin_sessions (token, token_hash, username, created_at, expires_at, stage)"
        " VALUES ('s', 's', 'amy', '2026-01-01', '2099-01-01', 'full');"
        "INSERT INTO reauth_tickets (session_token_hash, username, granted_at, expires_at)"
        " VALUES ('s', 'amy', '2026-01-01', '2099-01-01');"
    )
    conn.close()


def test_a_version_40_database_keeps_every_sign_in_and_everyone_may_ask(db_path):
    _v40_database(db_path)
    connection.check_schema_version(str(db_path))

    conn = connection.init_db(str(db_path))

    assert conn.execute("PRAGMA user_version").fetchone()[0] == 42
    assert _counts(conn, _ENDED) == [1, 1]
    assert [r[0] for r in conn.execute("SELECT may_ask FROM admin_users")] == [1]


def _v41_database(db_path) -> None:
    """A version 41 database with a film, its file and its download."""
    conn = connection.init_db(str(db_path))
    conn.executescript("DROP VIEW engine_file_places; DROP VIEW engine_grab_places;")
    for table in ("engine_disks", "engine_moves", "engine_parted_files"):
        conn.execute(f"DROP TABLE {table}")
    for table, column, _declared in connection._COLUMNS_42:
        for index in conn.execute(f"PRAGMA index_list({table})").fetchall():
            if column in [r["name"] for r in conn.execute(f"PRAGMA index_info({index['name']})")]:
                conn.execute(f"DROP INDEX {index['name']}")
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    conn.executescript(
        "PRAGMA user_version = 41;"
        "INSERT INTO engine_root_folders (id, kind, path, added_at)"
        " VALUES (1, 'movie', '/disks/media/films', 'then');"
        "INSERT INTO engine_movies (id, tmdb_id, title, root_folder_id, path, added_at)"
        " VALUES (1, 1, 'Film', 1, 'Film (2000)', 'then');"
        "INSERT INTO engine_movie_files (id, movie_id, relative_path, added_at)"
        " VALUES (1, 1, 'Film.mkv', 'then');"
        "INSERT INTO engine_grabs (id, tracking_id, kind, title_id, release_title, origin,"
        " state_since, created_at, updated_at)"
        " VALUES (1, 't', 'movie', 1, 'Film', 'press', 'then', 'then', 'then');"
    )
    conn.close()


def test_a_version_41_database_is_stepped_and_its_files_lie_where_they_did(db_path):
    _v41_database(db_path)

    conn = connection.init_db(str(db_path))

    assert conn.execute("PRAGMA user_version").fetchone()[0] == 42
    path = conn.execute("SELECT path FROM engine_file_places").fetchone()[0]
    assert path == "/disks/media/films/Film (2000)/Film.mkv"
    root = conn.execute("SELECT root FROM engine_grab_places").fetchone()[0]
    assert root == "/disks/media/films"
    assert conn.execute("SELECT disk_id FROM engine_root_folders").fetchone()[0] is None
    conn.close()


def test_the_stepped_database_still_takes_what_the_image_before_writes(db_path):
    _v40_database(db_path)
    connection.init_db(str(db_path)).close()

    # That image opens any version from 39 up, and names no column for who may ask.
    conn = sqlite3.connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] >= 39
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES ('bob', 'x', '2026-01-01', 'viewer')"
    )
    assert conn.execute("SELECT may_ask FROM admin_users WHERE username = 'bob'").fetchone()[0] == 1
    conn.close()


def test_a_step_waiting_for_a_code_ends_with_a_new_password(db_path):
    conn = connection.init_db(str(db_path))
    conn.executescript(
        "INSERT INTO admin_users (id, username, password_hash, created_at)"
        " VALUES (1, 'amy', 'x', '2026-01-01'), (2, 'bob', 'x', '2026-01-01');"
        "INSERT INTO sign_in_steps (token_hash, user_id, kind, expires_at)"
        " VALUES ('a', 1, 'code', '2099-01-01'), ('b', 2, 'code', '2099-01-01');"
    )

    conn.execute("UPDATE admin_users SET password_hash = 'y' WHERE id = 1")

    assert [r[0] for r in conn.execute("SELECT token_hash FROM sign_in_steps")] == ["b"]
