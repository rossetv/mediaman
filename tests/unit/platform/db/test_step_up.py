"""The step from version 36 to 37: the schema of a new database, with every row it held."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine import current
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.platform.db import connection, init_db
from mediaman.shared.time import now_iso
from tests.helpers.factories import insert_media_item, insert_scheduled_action
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

_TABLES, _TRIGGERS = (
    (Path(__file__).parents[3] / "fixtures" / "db" / "schema_v36.sql")
    .read_text()
    .split("CREATE TRIGGER", 1)
)
# What a column must hold where its table takes only certain values; any other gets one made of
# its name and the row's number, so that the rows of one number refer to each other.
_VALUES = {
    "arr_kind": "movie",
    "kind": "movie",
    "level": 1,
    "media_type": "movie",
    "monitor_new": "all",
    "role": "person",
    "scope": "movie",
    "sent": "grab",
    "series_type": "standard",
    "series_type_default": "standard",
    "service": "radarr",
    "state": "done",
    "step": "done",
    "subtitle": "on",
    "text": "words",
    "title_kind": "movie",
    "choice": 1,
    "source_disputed": 1,
}
_ONLY = {
    ("engine_title_aliases", "kind"): "series",
    ("language_copies", "state"): "ready",
    ("tvs", "kind"): "page",
    ("user_avatars", "kind"): "drawn",
    ("user_avatars", "file_name"): None,
    ("user_seen_titles", "through_season"): None,
    ("engine_grab_items", "episode_id"): None,
    ("watch_together", "user_id"): 1,
    ("watch_together", "with_id"): 2,
    # Rows the step has nothing to say of.
    ("scheduled_actions", "action"): "snoozed",
    ("engine_grabs", "state"): "imported",
}


def _value(table: str, column: str, sql_type: str, default: str | None, row: int) -> object:
    if (table, column) in _ONLY:
        return _ONLY[table, column]
    if column in _VALUES:
        return _VALUES[column]
    if (table, column) == ("media_items", "id"):
        column = "media_item_id"  # as the rows that refer to it call it
    if sql_type == "REAL":
        return row + 0.5
    if sql_type == "INTEGER":
        return row % 2 if default in ("0", "1") else row  # most of those take 0 and 1 alone
    return f"{column} {row}"


@pytest.fixture
def old(tmp_path) -> Path:
    """A database at version 36 with two rows in every table, each column of them filled."""
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(_TABLES)
        for table in _tables(conn):
            columns = conn.execute(f"PRAGMA table_info({table})").fetchall()
            for row in (1, 2):
                values = [_value(table, c[1], c[2], c[4], row) for c in columns]
                marks = ", ".join("?" * len(values))
                conn.execute(f"INSERT INTO {table} VALUES ({marks})", values)
        conn.executescript(f"CREATE TRIGGER{_TRIGGERS}")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    return path


def _tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    return [row[0] for row in rows]


def _rows(conn: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    """Every row of every table, with its rowid."""
    found = {}
    for table in _tables(conn):
        cursor = conn.execute(f"SELECT rowid AS 'row id', * FROM {table} ORDER BY rowid")
        names = [column[0] for column in cursor.description]
        found[table] = [dict(zip(names, row, strict=True)) for row in cursor]
    return found


def _shape(conn: sqlite3.Connection) -> dict[object, object]:
    """The columns (in any order), foreign keys and indexes of each table, and the code of the
    indexes and triggers. Not the cast tickets', which their own module makes."""
    shape: dict[object, object] = {}
    for table in _tables(conn):
        indexes = conn.execute(f"PRAGMA index_list({table})").fetchall()
        shape[table] = (
            {tuple(row)[1:] for row in conn.execute(f"PRAGMA table_xinfo({table})")},
            {tuple(row)[2:] for row in conn.execute(f"PRAGMA foreign_key_list({table})")},
            {
                (*tuple(index)[2:], *(row[2] for row in conn.execute(f"PRAGMA index_info({name})")))
                for index in indexes
                for name in [f"'{index[1]}'"]
            },
        )
    for kind, name, sql in conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE type != 'table' AND sql IS NOT NULL"
    ):
        shape[kind, name] = " ".join(sql.split())
    return {key: value for key, value in shape.items() if "cast_tickets" not in str(key)}


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def test_a_stepped_up_database_has_the_schema_of_a_new_one(old, tmp_path):
    stepped, new = init_db(str(old)), init_db(str(tmp_path / "new.db"))

    assert _shape(stepped) == _shape(new)
    assert _version(stepped) == _version(new) == 37


def test_the_step_keeps_every_row_of_the_tables_that_stay(old):
    with closing(sqlite3.connect(old)) as conn:
        before = _rows(conn)

    conn = init_db(str(old))

    after = _rows(conn)
    assert set(before) - set(after) == {
        "engine_shadow_decisions",
        "newsletter_deliveries",
        "pending_unmonitors",
        "recent_downloads",
        "refresh_runs",
        "show_move_files",
        "show_moves",
    }
    for table, rows in after.items():
        kept = [{name: row[name] for name in rows[0]} for row in before[table]]
        assert rows == kept, table
        assert len(rows) == 2, table
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_step_deletes_the_settings_nothing_reads_and_no_other(old):
    gone = {
        "tmdb_api_key",
        "plex_public_url",
        "openai_web_search_enabled",
        "gone_libraries",
        "nzbget_password",
    }
    with closing(sqlite3.connect(old)) as conn, conn:
        conn.executemany(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, 'x', '2026')",
            [(key,) for key in (*gone, "tmdb_read_token")],
        )

    conn = init_db(str(old))

    kept = {row[0] for row in conn.execute("SELECT key FROM settings")}
    assert kept == {"key 1", "key 2", "tmdb_read_token"}


def test_a_step_that_fails_or_is_killed_half_way_leaves_version_36_whole(
    old, tmp_path, monkeypatch
):
    killed = tmp_path / "killed"
    killed.mkdir()

    def half_way() -> str:
        # The files as they are now are what a kill at this moment leaves.
        for file in tmp_path.glob("old.db*"):
            shutil.copy(file, killed)
        raise OSError("disk full")

    with closing(sqlite3.connect(old)) as conn:
        before = _shape(conn), _rows(conn)
    monkeypatch.setattr(connection, "now_iso", half_way)

    with pytest.raises(OSError, match="disk full"):
        init_db(str(old))

    monkeypatch.undo()
    for path in (old, killed / "old.db"):
        with closing(sqlite3.connect(path)) as conn:
            assert _version(conn) == 36
            assert (_shape(conn), _rows(conn)) == before
        assert _version(init_db(str(path))) == 37


@pytest.fixture
def empty(tmp_path) -> sqlite3.Connection:
    """An open database at version 36 with no rows."""
    conn = sqlite3.connect(tmp_path / "empty.db")
    conn.executescript(f"{_TABLES}CREATE TRIGGER{_TRIGGERS}")
    yield conn
    conn.close()


def _season(conn: sqlite3.Connection, number: int, folder: Path) -> Path:
    file = folder / f"Show - s0{number}e01.mkv"
    file.write_bytes(b"x")
    insert_media_item(
        conn,
        id=f"s{number}",
        title="Show",
        plex_rating_key=f"s{number}",
        media_type="season",
        season_number=number,
        file_path=str(folder),
        file_size_bytes=1,
    )
    conn.execute(
        "UPDATE media_items SET tvdb_id = 81189, tracked_files = ? WHERE id = ?",
        (json.dumps([{"path": str(file), "size": 1}]), f"s{number}"),
    )
    conn.commit()
    return file


def test_a_deletion_booked_by_date_takes_no_file_beside_an_evicted_title(
    empty, tmp_path, monkeypatch
):
    root = tmp_path / "tv"
    show = root / "Show"
    show.mkdir(parents=True)
    (root / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    # A delete needs the running engine; this one holds no title.
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC))])
    _season(empty, 1, show)
    nobody_chose = _season(empty, 2, show)
    insert_scheduled_action(
        empty, media_item_id="s2", action="scheduled_deletion", execute_at="2020-01-01"
    )

    conn = init_db(str(tmp_path / "empty.db"))
    evicting = schedule_eviction(conn, "s1", "for:Another", now_iso())
    conn.commit()
    DeletionExecutor(conn=conn).execute(only={evicting})

    assert nobody_chose.exists()


def test_the_step_keeps_an_eviction_under_way_and_the_keeps(empty, tmp_path):
    for key in ("a", "b", "c"):
        insert_media_item(empty, id=key, plex_rating_key=key)
    empty.row_factory = sqlite3.Row
    evicting = schedule_eviction(empty, "a", "for:Another", now_iso())
    empty.commit()
    kept = insert_scheduled_action(empty, media_item_id="b", action="protected_forever", token="b")
    insert_scheduled_action(
        empty, media_item_id="c", action="scheduled_deletion", token="c", delete_status="deleting"
    )

    conn = init_db(str(tmp_path / "empty.db"))

    assert [row[0] for row in conn.execute("SELECT id FROM scheduled_actions")] == [evicting, kept]


def _grab(conn: sqlite3.Connection, state: str) -> None:
    movie = conn.execute(
        "INSERT INTO engine_movies (tmdb_id, title, added_at) VALUES (?, 'Film', '2026')",
        (sum(state.encode()),),
    ).lastrowid
    grab = conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, our_fault, created_at, updated_at)"
        " VALUES (?1, 'movie', ?2, 'Film', 'backlog', ?1, '2026', 1, '2026', '2026')",
        (state, movie),
    ).lastrowid
    conn.execute("INSERT INTO engine_grab_items (grab_id, movie_id) VALUES (?, ?)", (grab, movie))
    conn.commit()


def test_the_step_gives_up_a_held_download_once_and_leaves_the_others(empty, tmp_path):
    path = str(tmp_path / "empty.db")
    _grab(empty, "held")
    _grab(empty, "downloading")
    grabs = (
        "SELECT g.tracking_id, g.state, g.our_fault, i.active FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id ORDER BY g.id"
    )

    conn = init_db(path)

    # Its title is free to be searched for, and what it left is cleaned up as of a bad release.
    assert [tuple(row) for row in conn.execute(grabs)] == [
        ("held", "failed", 0, 0),
        ("downloading", "downloading", 1, 1),
    ]
    conn.execute("UPDATE engine_grabs SET state = 'held' WHERE tracking_id = 'downloading'")
    conn.commit()
    again = init_db(path)
    assert [row[1] for row in again.execute(grabs)] == ["failed", "held"]
