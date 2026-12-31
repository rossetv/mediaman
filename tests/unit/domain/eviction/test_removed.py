"""What went from the disks lately is known, whoever deleted it, even after a crash."""

from __future__ import annotations

import ast
import json
import os
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest

import mediaman
from mediaman.domain.eviction import removed
from mediaman.platform.db import get_db
from mediaman.platform.storage import deletion

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(removed, "now_utc", lambda: NOW)
    folder = tmp_path / "films" / "Glass Harbour"
    folder.mkdir(parents=True)
    return folder


def _file(folder: Path, name: str, size: int) -> dict[str, object]:
    (folder / name).write_bytes(b"x" * size)
    return {"path": str(folder / name), "size": size}


def _delete(conn, *files):
    root = str(Path(str(files[0]["path"])).parents[1])
    return deletion.delete_tracked_files(
        list(files), allowed_roots=[root], note=partial(removed.note_removal, conn)
    )


def test_a_file_is_noted_before_it_goes_so_that_a_crash_does_not_forget_it(
    conn, library, monkeypatch
):
    film = _file(library, "film.mkv", 100)
    _file(library, "film.en.srt", 7)
    seen = []
    unlink = os.unlink

    def crash_after(path, **kw):
        # What another process would read, were this one to stop here.
        seen.append({(r.path, r.bytes) for r in removed.removals(get_db())})
        unlink(path, **kw)

    monkeypatch.setattr(deletion.os, "unlink", crash_after)
    _delete(conn, film)

    subtitle = str(library / "film.en.srt")
    assert seen == [{(film["path"], 100)}, {(film["path"], 100), (subtitle, 7)}]


def test_a_file_that_stayed_or_that_another_link_keeps_frees_nothing(conn, library, monkeypatch):
    linked, stuck = _file(library, "linked.mkv", 5), _file(library, "stuck.mkv", 5)
    os.link(str(linked["path"]), library / "seed.bin")
    monkeypatch.setattr(deletion.os, "unlink", lambda path, **kw: (_ for _ in ()).throw(OSError()))

    _delete(conn, linked, stuck)

    # The evictor counts none whose file is still there.
    assert [os.path.exists(one.path) for one in removed.removals(conn)] == [True]


def test_a_file_another_link_keeps_is_asked_about_before_it_goes_too(library):
    linked = _file(library, "linked.mkv", 5)
    os.link(str(linked["path"]), library / "seed.bin")

    def refuse(path, size):
        raise OSError("not now")

    deletion.delete_tracked_files([linked], allowed_roots=[str(library.parent)], note=refuse)

    assert os.path.exists(str(linked["path"]))


def test_a_note_an_earlier_version_left_of_a_whole_disk_is_passed_over(conn):
    conn.execute(
        "INSERT INTO eviction_meta (key, value) VALUES ('removed:/media/films', ?)",
        (NOW.isoformat(),),
    )
    conn.commit()
    removed.note_removal(conn, "/media/films/a.mkv", 5, at=NOW)

    assert [one.path for one in removed.removals(conn)] == ["/media/films/a.mkv"]
    # A disk whose space is still waited for, as one a library left meanwhile stays.
    conn.execute("INSERT INTO eviction_meta (key, value) VALUES ('space:/gone', '{}')")
    conn.commit()
    removed.forget_old(conn, NOW + timedelta(days=2))
    left = conn.execute("SELECT COUNT(*) FROM eviction_meta WHERE key LIKE 'removed:%'")
    assert left.fetchone()[0] == 0


def test_what_a_stopped_download_has_is_waited_for_until_the_client_has_removed_it(
    conn, monkeypatch
):
    monkeypatch.setattr(removed, "now_utc", lambda: NOW)
    for name in ("a", "b"):
        removed.save_there(conn, {name: {"/media/films": (3, 2), "/media/shows": (0, 0)}})
        removed.await_stopped(conn, name)
        conn.commit()
        assert removed.read_there(conn) == {}
    later = NOW + timedelta(days=3)
    removed.forget_old(conn, later)
    removed.follow_stopped(conn, lambda ref: "not yet")
    assert [one.is_recent(later) for one in removed.removals(conn)] == [True, True]

    monkeypatch.setattr(removed, "now_utc", lambda: later)
    removed.follow_stopped(conn, lambda ref: "gone" if ref == "a" else "refused")

    [left] = removed.removals(conn)
    assert left.bytes == 5
    assert left.is_recent(later) and not left.is_recent(later + removed.COMES_WITHIN)


def test_every_delete_of_library_files_tells_of_them():
    """One that forgot to would have titles evicted for space that is on its way."""
    untold = []
    for path in Path(mediaman.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            deletes = {k.arg for k in node.keywords} >= {"allowed_roots", "protected_paths"}
            if (name == "delete_tracked_files" or deletes) and "note" not in {
                k.arg for k in node.keywords
            }:
                untold.append(f"{path.name}:{node.lineno}")
    assert untold == []


@pytest.mark.parametrize("number", [float("inf"), float("nan"), "a"])
def test_a_kept_number_that_is_none_is_taken_as_nothing_kept(conn, number):
    removed.note_removal(conn, "/media/film.mkv", 7, at=NOW)
    removed.save_there(conn, {"Film": {"/media": (5, 0)}})
    removed.save_watch(conn, "/media", removed.Watch(NOW, 9, {"Film": 3}, gone=4))
    conn.execute(
        "UPDATE eviction_meta SET value = ? WHERE key = 'removed:/media/film.mkv'",
        (json.dumps({"bytes": number, "at": NOW.isoformat()}),),
    )
    conn.execute(
        "UPDATE eviction_meta SET value = ? WHERE key = 'there'",
        (json.dumps({"Film": {"/media": [5, number]}}),),
    )
    conn.execute(
        "UPDATE eviction_meta SET value = json_set(value, '$.gone', 'x') WHERE key = 'space:/media'"
    )
    text = conn.execute("SELECT value FROM eviction_meta WHERE key = 'space:/media'").fetchone()[0]
    conn.execute(
        "UPDATE eviction_meta SET value = ? WHERE key = 'space:/media'",
        (text.replace('"x"', json.dumps(number)),),
    )

    assert removed.removals(conn) == []
    assert removed.read_there(conn) is None
    assert removed.read_watch(conn, "/media") is None


@pytest.mark.parametrize(
    ("folders", "where", "whose"),
    [
        (["/films/A"], "/films/A", "its"),
        (["/films/A: B", "/films/C"], "/films/A: B and one other folder", "their"),
        (["/films/A", "/films/B", "/films/C"], "/films/A and 2 other folders", "their"),
    ],
)
def test_the_folders_mediaman_may_not_write_to_are_told_from_what_is_kept_of_them(
    folders, where, whose
):
    assert removed.shut_words(removed.with_shut("for:Paper Lanterns", folders)) == (
        f"mediaman can\u2019t write to {where}, so nothing there can be evicted."
        f" Check {whose} permissions."
    )


def test_a_wait_with_every_folder_open_tells_of_none():
    assert removed.with_shut("for:Paper Lanterns", []) == "for:Paper Lanterns"
    assert removed.shut_words("for:Paper Lanterns") == removed.shut_words(None) == ""
