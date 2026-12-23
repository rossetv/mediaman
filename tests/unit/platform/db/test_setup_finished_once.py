"""An install that already had people when it first started this version has finished setup;
a new one goes through setup, even when restarted part-way."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.domain.setup import progress
from mediaman.domain.setup.progress import read_progress
from mediaman.platform.db import connection
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401


def _add_user(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('amy', 'unused', 'admin', '2026-01-01')"
    )
    conn.commit()
    conn.close()


def _finished(path: str) -> bool:
    conn = connection.init_db(path)
    conn.row_factory = sqlite3.Row
    try:
        return read_progress(conn)["finished"]
    finally:
        conn.close()


def test_an_install_with_people_before_its_first_start_here_is_finished(tmp_path):
    path = str(tmp_path / "mediaman.db")
    # An older version's database: its tables, a person, and no word of setup finishing.
    conn = sqlite3.connect(path)
    conn.executescript(connection.SCHEMA)
    conn.close()
    _add_user(path)

    assert _finished(path) is True


def test_a_new_install_restarted_after_its_first_account_is_not_finished(tmp_path):
    path = str(tmp_path / "mediaman.db")
    connection.init_db(path).close()
    _add_user(path)

    assert _finished(path) is False


def test_the_step_writes_no_setting_on_a_new_install(tmp_path):
    path = str(tmp_path / "mediaman.db")
    conn = connection.init_db(path)

    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize(
    "used",
    [
        "INSERT INTO download_notifications (email, title, media_type, service, created_at)"
        " VALUES ('amy@example.com', 'A Film', 'movie', 'engine', '2026')",
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', 'on', 0, '2026')",
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('one', 'https://indexer.example.invalid', 'x', '2026');"
        "INSERT INTO engine_download_clients (name, kind, url)"
        " VALUES ('NZBGet', 'nzbget', 'http://nzbget.example.invalid')",
        "INSERT INTO engine_movies (tmdb_id, title, added_at) VALUES (1, 'A Film', '2026')",
        "INSERT INTO scan_runs (started_at, finished_at, status) VALUES ('2026', '2026', 'done')",
    ],
    ids=[
        "someone waits to hear of a download",
        "cleanup is switched on",
        "an indexer and a download client",
        "a title",
        "a past scan",
    ],
)
def test_an_install_in_use_before_this_version_is_held_back_by_nothing(tmp_path, used):
    path = str(tmp_path / "mediaman.db")
    conn = connection.init_db(path)
    # As the version before leaves it: looked at once, its setup's end never saved.
    conn.execute(
        "UPDATE eviction_meta SET value = '2026-01-01T00:00:00+00:00'"
        " WHERE key = 'setup_finished_checked'"
    )
    conn.executescript(used)
    conn.commit()
    conn.close()
    _add_user(path)

    conn = connection.init_db(path)
    conn.row_factory = sqlite3.Row
    try:
        assert read_progress(conn)["finished"] is True
        assert not progress.setup_under_way(conn)
    finally:
        conn.close()
