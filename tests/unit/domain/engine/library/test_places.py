"""The disks of the library folders, and where each file lies."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import places, presence, store
from tests.helpers.factories import insert_settings
from tests.helpers.mountinfo import container_mounts

NOW = "2026-03-01T12:00:00+00:00"


def _root(conn, path, kind="movie"):
    path.mkdir(parents=True, exist_ok=True)
    return store.add_root_folder(conn, kind, str(path), NOW)


def _disk(conn, path, **columns):
    values = {"name": path.rsplit("/", 1)[-1], "path": path, "added_at": NOW, **columns}
    cur = conn.execute(
        f"INSERT INTO engine_disks ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        list(values.values()),
    )
    return cur.lastrowid


def _on(conn, root_id, disk_id, library=None):
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ? WHERE id = ?",
        (disk_id, library, root_id),
    )


def _rows(conn):
    return [tuple(r) for r in conn.execute("SELECT path, shared, state FROM engine_disks")]


@pytest.fixture(autouse=True)
def two_disks(tmp_path, monkeypatch):
    """``garage`` and ``shed`` are each a mounted disk, whatever this machine has mounted."""
    container_mounts(
        monkeypatch,
        tmp_path,
        "31 20 0:41 /host/garage {base}/garage rw - ext4 /dev/garage rw",
        "32 20 0:42 /host/shed {base}/shed rw - ext4 /dev/shed rw",
    )


def test_folders_of_one_disk_get_one_row_and_a_second_look_adds_none(conn, tmp_path):
    _root(conn, tmp_path / "garage" / "films")
    _root(conn, tmp_path / "garage" / "tv", "tv")

    places.ensure_disks(conn)
    places.ensure_disks(conn)

    assert _rows(conn) == [(str(tmp_path / "garage"), 0, "in_use")]
    [disk] = places.disks(conn)
    assert [r.path.rsplit("/", 1)[-1] for r in disk.roots] == ["films", "tv"]


def test_disks_whose_paths_end_alike_get_two_names(conn, tmp_path):
    _root(conn, tmp_path / "garage" / "media" / "films")
    _root(conn, tmp_path / "shed" / "media" / "films")

    places.ensure_disks(conn)

    assert [d.name for d in places.disks(conn)] == ["garage", "shed"]


def test_a_folder_added_later_joins_its_disk_which_widens_to_hold_it(conn, tmp_path):
    films = _root(conn, tmp_path / "garage" / "a" / "films")
    places.ensure_disks(conn)
    other = _root(conn, tmp_path / "garage" / "b" / "tv", "tv")

    places.ensure_disks(conn)

    [disk] = places.disks(conn)
    assert disk.path == str(tmp_path / "garage")
    assert [r.id for r in disk.roots] == [films, other]


def test_an_unplugged_disk_is_given_no_row_until_it_is_back(conn, tmp_path):
    folder = tmp_path / "garage" / "films"
    _root(conn, folder)
    (folder / "Film").mkdir()
    presence.note_seen(conn, lambda root: False)
    (folder / "Film").rmdir()

    places.ensure_disks(conn)

    assert _rows(conn) == []


def test_an_empty_marker_is_given_a_word_and_the_word_is_noted(conn, tmp_path):
    folder = tmp_path / "garage" / "films"
    _root(conn, folder)
    (folder / "Film").mkdir()
    (folder / presence.MARKER).touch()

    places.ensure_disks(conn)

    word = (folder / presence.MARKER).read_text()
    assert word
    noted = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"library_seen:{folder}",)
    ).fetchone()
    assert noted[0] == f"1:{word}"


@pytest.mark.parametrize(
    ("path", "others", "name"),
    [
        ("/disks/garage/media", ["/disks/shed/media"], "garage"),
        ("/disks/Archive", [], "Archive"),
        ("/mnt/one/films", ["/mnt/two/films"], "one"),
        ("/media", [], "media"),
    ],
)
def test_a_disk_is_named_by_what_tells_it_apart(path, others, name):
    assert places.short_name(path, others) == name


def test_a_library_has_its_own_folders_and_those_on_shared_disks_but_none_gone(conn):
    insert_settings(conn, disk_thresholds=json.dumps({"1": {"path": "/disks/media/films/"}}))
    own = store.add_root_folder(conn, "movie", "/disks/media/films", NOW)
    shared = store.add_root_folder(conn, "movie", "/disks/garage/films", NOW)
    kept = store.add_root_folder(conn, "movie", "/disks/flash/films", NOW)
    lost = store.add_root_folder(conn, "movie", "/disks/shoebox/films", NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=own)
    _on(conn, shared, _disk(conn, "/disks/garage", shared=1), "1")
    _on(conn, kept, _disk(conn, "/disks/flash"), "1")
    _on(conn, lost, _disk(conn, "/disks/shoebox", shared=1, state="gone"), "1")

    assert places.folders(conn) == {"1": ["/disks/media/films", "/disks/garage/films"]}


def test_a_new_title_goes_only_to_a_disk_that_is_in_use_set_up_and_well(conn):
    own = store.add_root_folder(conn, "movie", "/disks/media/films", NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=own)
    cases = {
        "garage": {},
        "shoebox": {"state": "emptying"},
        "flash": {"bad_since": NOW},
        "passport": {"state": "adding"},
    }
    for name, columns in cases.items():
        root = store.add_root_folder(conn, "movie", f"/disks/{name}/films", NOW)
        _on(conn, root, _disk(conn, f"/disks/{name}", shared=1, **columns), "1")

    # The library's own folder has no disk yet, and takes titles as it always did.
    assert [r.path for r in places.roots_for(conn, "1", "movie")] == [
        "/disks/media/films",
        "/disks/garage/films",
    ]


def test_a_file_lies_where_it_says_and_else_where_its_title_is(conn):
    home = store.add_root_folder(conn, "movie", "/disks/media/films", NOW)
    other = store.add_root_folder(conn, "movie", "/disks/garage/films", NOW)
    movie = store.add_movie(
        conn, tmdb_id=1, title="Film", now=NOW, root_folder_id=home, path="Film (2000)"
    )
    plain = store.add_movie_file(conn, movie, "a.mkv", NOW)
    away = store.add_movie_file(conn, movie, "b.mkv", NOW, root_folder_id=other, folder="Film")

    assert places.file_path(conn, "movie", plain) == "/disks/media/films/Film (2000)/a.mkv"
    assert places.file_path(conn, "movie", away) == "/disks/garage/films/Film/b.mkv"
    assert places.root_of_file(conn, "movie", away).id == other
    assert places.root_of_file(conn, "episode", away) is None


def test_a_disks_own_category_is_used_before_the_clients(conn):
    root = places.Root(1, "/disks/garage/films", "movie", "1", None, None, None)

    assert places.category_for(root, "movie", {"movie": "mm-movies"}) == "mm-movies"
    own = root._replace(category="mm-movies-garage")
    assert places.category_for(own, "movie", {"movie": "mm-movies"}) == "mm-movies-garage"


@pytest.mark.parametrize(
    ("second", "shared"),
    [({"shared": 1}, True), ({}, False), ({"shared": 1, "state": "adding"}, False)],
)
def test_disks_are_shared_once_two_are_in_use_and_one_serves_every_library(conn, second, shared):
    _disk(conn, "/disks/media")
    _disk(conn, "/disks/garage", **second)

    assert places.is_shared(conn) is shared


def test_a_new_disks_nzbget_step_is_waited_for_no_longer_than_six_hours(conn):
    since = datetime(2026, 3, 1, 12, tzinfo=UTC)
    setup = {"nzbget": {"state": "todo", "since": since.isoformat()}}
    _disk(conn, "/disks/garage", state="adding", setup=json.dumps(setup))

    assert places.nzbget_waits(conn, since + timedelta(hours=5))
    assert not places.nzbget_waits(conn, since + timedelta(hours=7))


@pytest.mark.parametrize("own_mount", [True, False])
def test_a_folder_taken_out_and_added_again_finds_its_disks_row(
    conn, tmp_path, monkeypatch, own_mount
):
    if own_mount:
        # Nothing above the folder is on its mount, so the disk's path is the folder's own.
        monkeypatch.setattr(places.mounts, "same_mount", lambda *args: False)
    films = _root(conn, tmp_path / "garage" / "films")
    places.ensure_disks(conn)
    [row] = places.disks(conn)
    store.remove_root_folder(conn, films)
    again = _root(conn, tmp_path / "garage" / "films")
    other = _root(conn, tmp_path / "shed" / "films")

    places.ensure_disks(conn)
    places.ensure_disks(conn)

    first, second = places.disks(conn)
    assert (first.id, [r.id for r in first.roots]) == (row.id, [again])
    assert [r.id for r in second.roots] == [other]


def test_another_folder_of_a_disk_left_with_none_takes_its_row(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(places.mounts, "same_mount", lambda *args: False)
    films = _root(conn, tmp_path / "garage" / "films")
    places.ensure_disks(conn)
    store.remove_root_folder(conn, films)
    _root(conn, tmp_path / "garage" / "movies")

    places.ensure_disks(conn)
    places.ensure_disks(conn)

    [disk] = places.disks(conn)
    assert len(disk.roots) == 1


def test_setting_up_a_folder_of_a_gone_disk_again_has_it_back_in_use(conn, tmp_path):
    folder = tmp_path / "garage" / "films"
    films = _root(conn, folder)
    places.ensure_disks(conn)
    conn.execute("UPDATE engine_disks SET state = 'gone', gone_at = ?", (NOW,))
    conn.commit()
    store.remove_root_folder(conn, films)
    _root(conn, folder)

    places.ensure_disks(conn)
    places.ensure_disks(conn)

    [disk] = places.disks(conn)
    assert disk.state == "in_use"
    assert conn.execute("SELECT gone_at FROM engine_disks").fetchone()[0] is None


def test_a_folder_on_another_disk_in_the_place_of_a_gone_one_does_not_have_that_back(
    conn, tmp_path
):
    garage = tmp_path / "garage"
    films = _root(conn, garage / "films")
    _root(conn, garage / "tv")
    places.ensure_disks(conn)
    conn.execute(
        "UPDATE engine_disks SET path = ?, state = 'gone', gone_at = ?", (str(garage), NOW)
    )
    conn.execute("INSERT INTO engine_meta VALUES (?, '1:old')", (f"library_seen:{garage}/films",))
    (garage / "films" / ".mediaman-root").write_text("another")
    (garage / "films" / "Old Harbour").mkdir()
    conn.commit()
    _root(conn, garage / "anime")

    places.ensure_disks(conn)

    [gone, new] = places.disks(conn, "gone", "in_use")
    assert (gone.state, new.state) == ("gone", "in_use")
    assert films in {r.id for r in gone.roots} and len(new.roots) == 1


def test_a_disk_that_cannot_be_written_down_keeps_no_other_from_its_row(
    conn, tmp_path, monkeypatch
):
    _root(conn, tmp_path / "garage" / "films")
    _root(conn, tmp_path / "shed" / "films")
    name = places.short_name

    def refused(path, others):
        if path.endswith("garage"):
            raise sqlite3.IntegrityError("refused")
        return name(path, others)

    monkeypatch.setattr(places, "short_name", refused)

    places.ensure_disks(conn)

    assert [d.path for d in places.disks(conn)] == [str(tmp_path / "shed")]
