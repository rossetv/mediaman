"""A library folder that was renamed is told from one whose disk is out, and only then followed."""

from __future__ import annotations

import json
import os

import pytest

from mediaman.domain.disks import moved, plex_folders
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
