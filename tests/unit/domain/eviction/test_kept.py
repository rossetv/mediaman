"""Which titles are kept under another key, asked of all at once: the answer of each is the one
it gets when asked alone."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mediaman.domain.eviction import kept as kept_module
from mediaman.domain.eviction.kept import kept_under_another_key
from mediaman.domain.library.scanner.repository.rekeyed import is_kept_under_another_key
from tests.helpers.factories import insert_media_item

THEN, LATER, FUTURE = "2020-01-01T00:00:00+00:00", "2021-01-01T00:00:00+00:00", "2999-01-01"


def _title(conn, key, *, path="", files=(), show=None, season=None, library=1, **ids):
    """A film, or with *season* a season of *show*."""
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=key,
        media_type="movie" if season is None else "tv_season",
        show_title=show,
        show_rating_key=show,
        season_number=season,
        plex_library_id=library,
        file_path=path or f"/media/{key}",
    )
    values = {"tracked_files": json.dumps([{"path": f} for f in files]), **ids}
    sets = ", ".join(f"{column} = ?" for column in values)
    conn.execute(f"UPDATE media_items SET {sets} WHERE id = ?", (*values.values(), key))


def _insert(conn, table, **row):
    marks = ", ".join("?" * len(row))
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})", tuple(row.values()))


def _keep(conn, media_id, action="protected_forever", until=None):
    _insert(
        conn,
        "scheduled_actions",
        media_item_id=media_id,
        action=action,
        execute_at=until,
        scheduled_at=THEN,
        token=f"token-{media_id}",
    )


def _keep_show(conn, show, action="protected_forever", until=None):
    _insert(
        conn,
        "kept_shows",
        show_rating_key=show,
        show_title=show,
        action=action,
        execute_at=until,
        created_at=THEN,
    )


def _removed(conn, on, action, detail=""):
    _insert(conn, "audit_log", media_item_id=on, action=action, detail=detail, created_at=LATER)


def _library(conn) -> set[str]:
    """One group of titles for each way a keep reaches a title, or looks as if it did; the
    ids of those it keeps."""
    yes: set[str] = set()

    # Another key at the same folder, of which no file is known.
    _title(conn, "path-kept", path="/media/a")
    _title(conn, "path-new", path="/media/a")
    _keep(conn, "path-kept")
    yes.add("path-new")

    # A file in common, found by the folder it is in, under another path.
    _title(conn, "folder-kept", path="/media/b", files=["/media/b/f.mkv"])
    _title(conn, "folder-new", path="/media/b/f.mkv", files=["/media/b/f.mkv"])
    _keep(conn, "folder-kept", "snoozed", FUTURE)
    yes.add("folder-new")

    # Copies, by each id; one it last had; one gone from another library; none of another season.
    _title(conn, "tmdb-kept", tmdb_id=1)
    _title(conn, "tmdb-copy", tmdb_id=1)
    _title(conn, "lost-copy", last_tmdb_id=1)
    _title(conn, "far-copy", tmdb_id=1, library=2)
    _keep(conn, "tmdb-kept")
    yes |= {"tmdb-copy", "lost-copy"}
    _title(conn, "tvdb-kept", tvdb_id=2, library=2, unlisted=1)
    _title(conn, "tvdb-moved", tvdb_id=2, tmdb_id=20)
    _keep(conn, "tvdb-kept")
    yes.add("tvdb-moved")
    _title(conn, "season-kept", show="copies", season=1, tvdb_id=3)
    _title(conn, "season-copy", show="copies-again", season=1, tvdb_id=3)
    _title(conn, "season-other", show="copies-again", season=2, tvdb_id=3)
    _keep(conn, "season-kept")
    yes.add("season-copy")

    # A keep that ran out, and one a person removed from the copy since.
    _title(conn, "stale-kept", tmdb_id=4)
    _title(conn, "stale-copy", tmdb_id=4)
    _keep(conn, "stale-kept", "snoozed", THEN)
    _title(conn, "removed-kept", tmdb_id=5)
    _title(conn, "removed-copy", tmdb_id=5)
    _keep(conn, "removed-kept")
    _removed(conn, "removed-copy", "unprotected", "Protection removed by a person")

    # A kept show's season under another key, and the rest of that show.
    _title(conn, "key-old-1", show="key-old", season=1, path="/media/c/S1")
    _title(conn, "key-new-1", show="key-new", season=1, path="/media/c/S1")
    _title(conn, "key-new-2", show="key-new", season=2)
    _keep_show(conn, "key-old", "snoozed", FUTURE)
    yes |= {"key-new-1", "key-new-2"}

    # A kept show with the same ids, whatever the season.
    _title(conn, "ids-kept-3", show="ids-kept", season=3, tvdb_id=6)
    _title(conn, "ids-new-1", show="ids-new", season=1, tvdb_id=6)
    _keep_show(conn, "ids-kept")
    yes.add("ids-new-1")

    # A kept show that has this season's file.
    _title(conn, "file-kept-1", show="file-kept", season=1, path="/media/d", files=["/media/d/e"])
    _title(conn, "file-new-1", show="file-new", season=1, path="/media/d/e", files=["/media/d/e"])
    _keep_show(conn, "file-kept")
    yes.add("file-new-1")

    # A kept show Plex no longer lists, which had this season.
    _title(conn, "pruned-new-1", show="pruned-new", season=1, tmdb_id=7)
    _title(conn, "pruned-new-2", show="pruned-new", season=2, tmdb_id=7)
    _insert(
        conn,
        "pruned_show_seasons",
        show_rating_key="pruned",
        media_item_id="pruned-1",
        file_path="/media/e/S1",
        season_number=1,
        tmdb_id=7,
        plex_library_id=1,
    )
    _keep_show(conn, "pruned")
    yes.add("pruned-new-1")

    # A show keep that ran out, and one a person removed from the other show since.
    _title(conn, "over-1", show="over", season=1, tvdb_id=8)
    _title(conn, "over-new-1", show="over-new", season=1, tvdb_id=8)
    _keep_show(conn, "over", "snoozed", THEN)
    _title(conn, "undone-1", show="undone", season=1, tvdb_id=9)
    _title(conn, "undone-new-1", show="undone-new", season=1, tvdb_id=9)
    _keep_show(conn, "undone")
    _removed(conn, "undone-new", "removed_show_keep")

    _title(conn, "nobody", tmdb_id=10)
    conn.commit()
    return yes


def test_asked_of_all_at_once_every_title_gets_the_answer_it_gets_alone(conn):
    expected = _library(conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM media_items")]

    alone = {i for i in ids if is_kept_under_another_key(conn, i)}

    assert alone == expected
    assert kept_under_another_key(conn, ids) == alone


def test_with_no_live_keep_no_title_is_asked(conn, monkeypatch):
    _title(conn, "one", tmdb_id=1)
    _title(conn, "two", tmdb_id=1)
    _keep(conn, "one", "snoozed", THEN)
    _keep_show(conn, "show", "snoozed", THEN)
    conn.commit()
    monkeypatch.setattr(kept_module, "is_kept_under_another_key", pytest.fail)

    assert kept_under_another_key(conn, ["one", "two"]) == set()


def test_a_scan_in_the_middle_of_the_reading_hides_no_copy(conn):
    _title(conn, "kept", tmdb_id=1)
    _title(conn, "copy", tmdb_id=1)
    _keep(conn, "kept")
    conn.commit()
    scan = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2])

    def between(statement):
        if statement.endswith("FROM media_items"):
            with scan:
                scan.execute("UPDATE media_items SET tmdb_id = 2")

    conn.set_trace_callback(between)
    try:
        reached = kept_module.a_keep_could_reach(conn)
    finally:
        conn.set_trace_callback(None)
        scan.close()

    assert reached == {"kept", "copy"}


class _CountedRow(sqlite3.Row):
    reads = 0

    def __getitem__(self, key):
        _CountedRow.reads += 1
        return super().__getitem__(key)


def test_many_keeps_read_the_library_no_more_often_than_few(conn):
    for number in range(400):
        _title(conn, f"film-{number}", tmdb_id=number + 1)
    conn.row_factory = _CountedRow

    def reads(keeps) -> int:
        for number in keeps:
            _keep(conn, f"film-{number}")
        conn.commit()
        _CountedRow.reads = 0
        kept_under_another_key(conn, [])
        return _CountedRow.reads

    few = reads(range(2))

    assert reads(range(2, 300)) < 2 * few
