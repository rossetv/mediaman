"""The steps up from version 36: the schema of a new database, with every row it held."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.importing.run import Importer, Result
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.platform.db import connection, init_db
from mediaman.platform.storage import delete_tracked_files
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


# The tables with a column that is new, and empty.
_MARKED = ("engine_episode_files", "engine_movie_files")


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
    assert _version(stepped) == _version(new) == 39


@pytest.mark.parametrize("version", [37, 38])
def test_a_later_version_only_gets_what_came_after_it(tmp_path, version):
    path = str(tmp_path / "new.db")
    new = init_db(path)
    shape = _shape(new)
    _grab(new, "held")
    new.execute("CREATE TABLE keep_tokens_used (token_hash TEXT PRIMARY KEY, used_at TEXT)")
    for table, column in (
        ("engine_wanted_attempts", "next_search_at"),
        ("engine_episode_files", "length_stamp"),
        ("download_notifications", "gave_up_sent_at"),
    ):
        new.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    new.execute("ALTER TABLE scheduled_actions ADD COLUMN token_hash TEXT")
    new.execute(
        "CREATE UNIQUE INDEX idx_scheduled_actions_token_hash ON scheduled_actions(token_hash)"
    )
    insert_media_item(new, id="a")
    kept = insert_scheduled_action(new, media_item_id="a", action="protected_forever")
    new.execute("UPDATE scheduled_actions SET token_hash = 'h'")
    new.execute("INSERT INTO eviction_meta (key, value) VALUES ('upgrade_done', '1')")
    new.execute("INSERT INTO engine_meta (key, value) VALUES ('give_ups_recounted', '1')")
    if version == 37:
        for table in _MARKED:
            new.execute(f"ALTER TABLE {table} DROP COLUMN replaced_by")
    new.execute(f"PRAGMA user_version = {version}")
    new.commit()

    stepped = init_db(path)

    assert (_version(stepped), _shape(stepped)) == (39, shape)
    assert [row[0] for row in stepped.execute("SELECT id FROM scheduled_actions")] == [kept]
    markers = "('upgrade_done', 'give_ups_recounted')"
    for table in ("eviction_meta", "engine_meta"):
        assert not stepped.execute(f"SELECT 1 FROM {table} WHERE key IN {markers}").fetchone()
    # The step before gives up what is held: it is not made again.
    assert stepped.execute("SELECT state FROM engine_grabs").fetchone()[0] == "held"


def test_the_step_keeps_every_row_of_the_tables_that_stay(old):
    with closing(sqlite3.connect(old)) as conn:
        before = _rows(conn)

    conn = init_db(str(old))

    after = _rows(conn)
    assert set(before) - set(after) == {
        "engine_shadow_decisions",
        "keep_tokens_used",
        "newsletter_deliveries",
        "pending_unmonitors",
        "recent_downloads",
        "refresh_runs",
        "show_move_files",
        "show_moves",
    }
    for table, rows in after.items():
        new = {"replaced_by": None} if table in _MARKED else {}
        kept = [{name: (new | row)[name] for name in rows[0]} for row in before[table]]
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
        assert _version(init_db(str(path))) == 39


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


class _Show:
    """A show of two episodes in the library of version 36, each with a file of its own that a
    release holding both is replacing."""

    def __init__(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        self.conn, self.season = conn, tmp_path / "tv" / "Show" / "Season 1"
        self.season.mkdir(parents=True)
        (tmp_path / "in").mkdir()
        self.target, self.aside = self.season / "both.mkv", self.season / ".mediaman-old-0"
        conn.executescript(
            f"""
            INSERT INTO engine_root_folders (id, kind, path, added_at)
                VALUES (1, 'tv', '{tmp_path / "tv"}', '2026');
            INSERT INTO engine_series (id, tmdb_id, title, root_folder_id, path, added_at)
                VALUES (1, 1, 'Show', 1, 'Show', '2026');
            INSERT INTO engine_seasons (series_id, season_number) VALUES (1, 1);
            """
        )
        for n in (1, 2):
            self.file(n, f"old {n}.mkv", None)
            conn.execute(
                "INSERT INTO engine_episodes (id, series_id, season_number, episode_number, file_id)"
                " VALUES (?1, 1, 1, ?1, ?1)",
                (n,),
            )
        conn.execute(
            "INSERT INTO engine_grabs (id, tracking_id, kind, title_id, release_title, origin,"
            " state, state_since, created_at, updated_at) VALUES (1, 'trk', 'tv', 1,"
            " 'Show.S01E01E02.1080p.WEB-DL-GRP', 'press', 'importing', ?1, ?1, ?1)",
            (_AT,),
        )
        conn.execute("INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (1, 1), (1, 2)")

    def file(self, file_id: int, name: str, grab: int | None) -> None:
        (self.season / name).write_bytes(name.encode())
        self.conn.execute(
            "INSERT INTO engine_episode_files (id, series_id, relative_path, size_bytes, added_at,"
            " imported_from_grab_id) VALUES (?, 1, ?, ?, ?, ?)",
            (file_id, f"Season 1/{name}", len(name), _AT, grab),
        )

    def replaced(self, first: str, second: str, *, same_name: bool, recorded: bool) -> None:
        """The steps of the import, the second one only to delete the second old file, as the new
        file is in place."""
        if same_name:
            (self.season / "old 1.mkv").rename(self.aside)
            self.conn.execute(
                "UPDATE engine_episode_files SET relative_path = 'Season 1/both.mkv' WHERE id = 1"
            )
        if recorded:
            self.file(3, "both.mkv", 1)
            self.conn.execute("UPDATE engine_episodes SET file_id = 3")
        else:
            self.target.write_bytes(b"both.mkv")
        self.conn.executemany(
            "INSERT INTO engine_import_steps (grab_id, source_path, target_path, temp_path,"
            " old_file_id, size_bytes, step, updated_at) VALUES (1, ?, ?, ?, ?, 8, ?, ?)",
            [
                (_SOURCE, str(self.target), str(self.aside) if same_name else None, 1, first, _AT),
                (_SOURCE, None, None, 2, second, _AT),
            ],
        )
        self.conn.commit()


_AT = "2026-01-01T12:00:00+00:00"
_SOURCE = "/in/Show.S01E01E02.1080p.WEB-DL-GRP.mkv"


@pytest.mark.parametrize("same_name", [True, False], ids=["same name", "new name"])
@pytest.mark.parametrize(
    ("first", "second", "recorded"),
    [
        ("transferring", "planned", False),
        ("verified", "planned", False),
        ("verified", "planned", True),
        ("recorded", "planned", True),
        ("recorded", "recorded", True),
        ("old_removed", "planned", True),
        ("done", "recorded", True),
    ],
)
def test_an_import_the_version_before_was_at_ends_with_the_new_file_alone(
    empty, tmp_path, monkeypatch, first, second, recorded, same_name
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    show = _Show(empty, tmp_path)
    show.replaced(first, second, same_name=same_name, recorded=recorded)
    if first in ("old_removed", "done"):
        (show.aside if same_name else show.season / "old 1.mkv").unlink()
    deleted: list[str] = []

    def delete(files, **kw):
        deleted.extend(f["path"] for f in files if Path(f["path"]).exists())
        return delete_tracked_files(files, **kw)

    conn = init_db(str(tmp_path / "empty.db"))
    if recorded:
        waits = conn.execute(
            "SELECT relative_path, replaced_by FROM engine_episode_files WHERE id < 3"
        )
        at = show.aside.name if same_name else "old 1.mkv"
        assert [tuple(w) for w in waits] == [(f"Season 1/{at}", 3), ("Season 1/old 2.mkv", 3)]
    importer = Importer(lambda: conn, clock=lambda: _AT, delete=delete)
    for grab, _ in importer.unfinished():
        assert importer.resume(grab).result is Result.IMPORTED
    importer.sweep_leftovers()
    importer.sweep_leftovers()

    assert [(p.name, p.read_bytes()) for p in show.season.iterdir()] == [("both.mkv", b"both.mkv")]
    assert len(deleted) == len(set(deleted)) == (1 if first in ("old_removed", "done") else 2)
    files = conn.execute("SELECT relative_path FROM engine_episode_files").fetchall()
    assert [f[0] for f in files] == ["Season 1/both.mkv"]
    steps = conn.execute("SELECT step, old_file_id FROM engine_import_steps").fetchall()
    assert [tuple(s) for s in steps] == [("done", 1)]
    assert conn.execute("SELECT state FROM engine_grabs").fetchone()[0] == "imported"
