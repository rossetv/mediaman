"""A library folder that was renamed is told from one whose disk is out, and only then followed."""

from __future__ import annotations

import json
import os
import shutil
from types import SimpleNamespace

import pytest

from mediaman.domain.disks import adding, moved, plex_folders
from mediaman.domain.engine import config_store
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import places, plex_paths, presence, store
from mediaman.domain.engine.library.plex_folders import Decision, Library, written
from mediaman.platform.storage import mounts
from tests.helpers.factories import insert_settings

NOW = "2026-03-01T12:00:00+00:00"
FILM = "Old Harbour/Old Harbour.mkv"


@pytest.fixture(autouse=True)
def _one_mount(tmp_path, monkeypatch):
    monkeypatch.setattr(mounts, "_MOUNTINFO", str(tmp_path / "none"))
    presence._looks.reset()


@pytest.fixture
def media(tmp_path):
    return os.path.realpath(tmp_path) + "/Media"


@pytest.fixture
def films(conn, media):
    """The films' folder, with one film on record in it."""
    folder = f"{media}/films"
    _put(folder)
    root = store.add_root_folder(conn, "movie", folder, NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
    movie = store.add_movie(
        conn, tmdb_id=1, title="Old Harbour", now=NOW, plex_library_id="1",
        root_folder_id=root, path="Old Harbour",
    )  # fmt: skip
    store.add_movie_file(conn, movie, "Old Harbour.mkv", NOW, size_bytes=1)
    places.ensure_disks(conn)
    presence.note_seen(conn, mark_root)
    return folder


def _put(folder):
    os.makedirs(os.path.dirname(f"{folder}/{FILM}"))
    with open(f"{folder}/{FILM}", "w") as file:
        file.write("x")


def _gone(folder, to):
    os.rename(folder, to)
    presence._looks.reset()


def _plex_calls_it(conn, theirs, mine):
    """A scan found the films in Plex's folder *theirs*, which mediaman does not see."""
    decision = Decision(Library((theirs,), mine), ((theirs, mine),))
    insert_settings(conn, plex_folders_decided=json.dumps(written({"1": decision})))


def _root(conn):
    return places.disks(conn)[0].roots[0]


def test_a_folder_plex_names_otherwise_is_found_beside_the_old_one(conn, films, media):
    _plex_calls_it(conn, "/srv/films", films)
    _gone(films, f"{media}/movies")

    assert not moved.follow(conn, "1", ["/srv/films"])
    assert moved.follow(conn, "1", ["/srv/movies"])

    assert _root(conn).path == f"{media}/movies"
    assert presence.away(conn) == []


def test_while_plex_has_the_old_folder_by_its_own_name_no_other_is_taken(conn, films, media):
    _plex_calls_it(conn, "/srv/copies", films)
    _gone(films, f"{media}-unplugged")
    _put(f"{media}/copies")

    assert not moved.follow(conn, "1", ["/srv/copies"], asked=True)
    assert _root(conn).path == films


def test_an_empty_folder_is_never_taken_for_one_that_held_films(conn, films, media):
    _gone(films, f"{media}-unplugged")
    os.mkdir(f"{media}/movies")

    assert not moved.follow(conn, "1", [f"{media}/movies"], asked=True)


def test_a_folder_of_unknown_files_is_taken_only_as_a_person_asks(conn, films, media):
    _gone(films, f"{media}-unplugged")
    os.makedirs(f"{media}/movies/drama")

    assert not moved.follow(conn, "1", [f"{media}/movies"])
    assert moved.follow(conn, "1", [f"{media}/movies"], asked=True)


def test_the_folder_typed_for_a_library_goes_with_it(conn, films, media):
    insert_settings(conn, disk_thresholds=json.dumps({"1": {"path": films}}))
    _gone(films, f"{media}/movies")

    assert moved.follow(conn, "1", [f"{media}/movies"])
    assert plex_paths.library_folders(conn) == {"1": {f"{media}/movies"}}


def test_plex_is_not_given_back_a_folder_that_was_renamed(conn, films, media):
    conn.execute("UPDATE engine_root_folders SET plex_path = path, plex_library_id = '1'")
    conn.commit()
    _gone(films, f"{media}/movies")

    class Plex:
        def folders(self, library):
            return [f"{media}/movies"]

        def set_folders(self, library, folders):
            raise AssertionError(folders)

    plex_folders.settle(conn, Plex())

    assert (_root(conn).path, _root(conn).plex_path) == (f"{media}/movies",) * 2


@pytest.mark.parametrize("alone", [True, False])
def test_a_folder_moved_to_another_disk_in_use_is_on_that_one(conn, films, media, alone):
    """The disk it left stays only for what else is on it."""
    old = places.disks(conn)[0].id
    conn.execute("UPDATE engine_disks SET path = ? WHERE id = ?", (media, old))
    archive = f"{media}-archive"
    new = conn.execute(
        "INSERT INTO engine_disks (name, path, added_at) VALUES ('Archive', ?, ?)", (archive, NOW)
    ).lastrowid
    conn.commit()
    if not alone:
        os.mkdir(f"{media}/tv")
        store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
        conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE kind = 'tv'", (old,))
        conn.commit()
    os.mkdir(archive)
    _gone(films, f"{archive}/films")

    assert moved.follow(conn, "1", [f"{archive}/films"])

    held = {d.id: [r.path for r in d.roots] for d in places.disks(conn)}
    assert held == {new: [f"{archive}/films"]} | ({} if alone else {old: [f"{media}/tv"]})


# --- Several disks ---


@pytest.fixture
def two(conn, tmp_path, monkeypatch):
    """The films on two disks, one film on each, and Plex, which lists both folders."""
    top = os.path.realpath(tmp_path)
    disks = [f"{top}/Media", f"{top}/Passport"]
    folders = [f"{disk}/films" for disk in disks]
    for number, (disk, folder) in enumerate(zip(disks, folders, strict=True)):
        name = f"Old Harbour {number}"
        os.makedirs(f"{folder}/{name}")
        with open(f"{folder}/{name}/film.mkv", "w") as file:
            file.write("x")
        root = store.add_root_folder(conn, "movie", folder, NOW)
        made = conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (f"Disk {number}", disk, NOW),
        )
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1', plex_path = path"
            " WHERE id = ?",
            (made.lastrowid, root),
        )
        conn.commit()
        if not number:
            config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
        movie = store.add_movie(
            conn, tmdb_id=number + 1, title=name, now=NOW, plex_library_id="1",
            root_folder_id=root, path=name,
        )  # fmt: skip
        store.add_movie_file(conn, movie, "film.mkv", NOW, size_bytes=1)
    presence.note_seen(conn, mark_root)
    return SimpleNamespace(media=folders[0], passport=folders[1], disk=disks[1])


class _Plex:
    def __init__(self, *folders):
        self.listed = list(folders)

    def folders(self, library):
        return self.listed

    def set_folders(self, library, folders):
        self.listed = folders


def _paths(conn):
    return [r["path"] for r in store.list_root_folders(conn)]


def test_a_folder_renamed_on_one_of_several_disks_is_followed_and_the_old_one_stays_out_of_plex(
    conn, two
):
    new = f"{two.disk}/movies"
    _gone(two.passport, new)
    plex = _Plex(two.media, new)

    plex_folders.settle(conn, plex)

    assert plex.listed == [two.media, new] == _paths(conn)
    assert presence.away(conn) == []


def test_a_missing_folder_goes_back_into_plex_only_once_it_is_there_again(conn, two):
    _gone(two.passport, f"{two.disk}/movies")
    plex = _Plex(two.media)

    plex_folders.settle(conn, plex)
    assert plex.listed == [two.media] and moved.lost(conn) == {two.passport}

    _gone(f"{two.disk}/movies", two.passport)
    plex_folders.settle(conn, plex)
    assert plex.listed == [two.media, two.passport] and moved.lost(conn) == set()


@pytest.mark.parametrize("mount_point", [False, True])
def test_a_disk_that_is_out_has_lost_no_folder_and_keeps_its_own(conn, two, mount_point):
    _gone(two.disk, f"{two.disk}-out")
    if mount_point:
        os.mkdir(two.disk)
    # Plex has a copy of its film in a folder of another disk.
    copy = f"{two.media}-copy"
    shutil.copytree(f"{two.disk}-out/films", copy)

    assert moved.lost(conn) == set()
    assert not moved.follow(conn, "1", [two.media, copy], asked=True)
    assert _paths(conn) == [two.media, two.passport]


def test_of_several_folders_none_is_taken_on_plexs_word_alone(conn, two):
    _gone(two.passport, f"{two.disk}-elsewhere")
    os.makedirs(f"{two.disk}/holiday/Beach")

    listed = {"1": [two.media, f"{two.disk}/holiday"]}
    assert not moved.look_again(conn, 2, listed)
    assert _paths(conn) == [two.media, two.passport]


def test_a_press_finds_the_folder_on_a_disk_that_is_not_the_librarys_first(conn, two):
    _gone(two.passport, f"{two.disk}/movies")

    assert moved.look_again(conn, 2, {"1": [two.media, f"{two.disk}/movies"]})


# --- Which folder can be a library's ---


@pytest.mark.parametrize(
    ("folder", "why"),
    [
        ("", "holds"),
        ("/films", "a library of films"),
        ("/films/anime", "is inside"),
        ("/tv", "another library in Plex"),
        ("/anime", None),
        ("/cartoons", None),
    ],
)
def test_a_folder_that_cannot_be_a_librarys_is_told_with_the_reason(
    conn, films, media, folder, why
):
    for name in ("tv", "anime", "cartoons"):
        os.mkdir(f"{media}/{name}")
    listed = {"1": ["/srv/films"], "2": ["/srv/tv"], "3": ["/srv/anime"]}

    said = moved.why_not(conn, "3", "anime", f"{media}{folder}", listed)

    assert said is None if why is None else why in said


def test_the_first_library_does_not_take_the_whole_disk_for_its_folder(conn, media):
    os.makedirs(f"{media}/films")
    listed = {"1": ["/srv/films"], "2": ["/srv/tv"]}

    assert f"{media}/films" in moved.why_not(conn, "1", "movie", media, listed)


def test_a_folder_typed_that_cannot_be_the_librarys_gives_way_to_the_one_plex_has(
    conn, films, media
):
    os.mkdir(f"{media}/anime")
    listed = {"1": [films], "3": [f"{media}/anime"]}
    insert_settings(
        conn,
        plex_libraries='["1", "3"]',
        disk_thresholds=json.dumps({"3": {"path": media}}),
        setup_plex_locations=json.dumps(listed),
    )

    class Plex:
        def get_libraries(self):
            return [{"id": "3", "type": "show", "title": "Anime"}]

    adding._take_plex_folder(conn, "3", Plex())

    assert plex_paths.library_folders(conn)["3"] == {f"{media}/anime"}
