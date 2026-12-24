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
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 39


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
