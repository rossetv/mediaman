"""How far titles may go for the room the fast disks keep ready for new ones."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.library import store
from mediaman.domain.eviction import ready
from mediaman.domain.eviction.ready import Room

AT = "2026-03-01T12:00:00+00:00"
KEPT = 100
SHORT, WHOLE = Room(KEPT, 40, True), Room(KEPT, 0, False)


class Library:
    """A library on shared disks that holds one film of 1000 bytes, and was looked at once."""

    def __init__(self, conn):
        self.conn = conn
        self.films = 0
        self.add_disk("media")
        self.old = self.found(1000)
        assert self.look() == 0

    def add_disk(self, name):
        disk = self.conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (name, f"/{name}", AT),
        ).lastrowid
        self.root = store.add_root_folder(self.conn, "movie", f"/{name}/films", AT)
        self.conn.execute(
            "UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, self.root)
        )

    def found(self, size, grab=None, of=None):
        """A file somebody else put there, or that came with the download *grab*; its id."""
        self.films += 1
        film = of or store.add_movie(
            self.conn,
            tmdb_id=self.films,
            title=f"Film {self.films}",
            now=AT,
            root_folder_id=self.root,
            path=f"Film {self.films}",
        )
        store.add_movie_file(
            self.conn, film, f"{self.films}.mkv", AT, size_bytes=size, imported_from_grab_id=grab
        )
        return film

    def comes(self, size, *, instead_of=None):
        """mediaman downloads a film, or a better copy *instead_of* the one it has."""
        grab = self.conn.execute(
            "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin,"
            " state_since, created_at, updated_at) VALUES (?1, 'movie', 1, ?1, ?2, ?3, ?3, ?3)",
            (f"grab {self.films}", "upgrade" if instead_of else "press", AT),
        ).lastrowid
        if instead_of:
            self.goes(instead_of)
        return self.found(size, grab, instead_of)

    def goes(self, film):
        self.conn.execute("DELETE FROM engine_movie_files WHERE movie_id = ?", (film,))

    def look(self, room=SHORT, **given):
        return ready.credit(self.conn, room, **given)


@pytest.fixture
def library(conn):
    return Library(conn)


def test_what_comes_gives_a_quarter_more_than_it_brings_and_what_goes_takes_its_own(library):
    library.comes(40)
    assert library.look() == 50
    went = library.comes(20)
    assert library.look() == 75
    library.goes(went)
    assert library.look() == 55
    assert library.look() == 55, "counted once"


def test_what_comes_and_goes_between_two_looks_counts_as_much_as_apart(library):
    went = library.comes(20)
    library.look()
    library.goes(went)
    library.comes(40)

    assert library.look() == 25 - 20 + 50


def test_a_better_copy_makes_up_for_the_one_it_replaces_and_gives_no_more(library):
    film = library.comes(20)
    assert library.look() == 25
    library.comes(28, instead_of=film)
    assert library.look() == 25
    library.comes(12, instead_of=film)
    assert library.look() == 25 - 16


def test_what_mediaman_did_not_download_gives_nothing_and_takes_its_own_as_it_goes(library):
    film = library.found(30)
    assert library.look() == 0
    library.goes(film)
    assert library.look() == -30


def test_neither_side_grows_beyond_the_room_that_is_kept(library):
    library.comes(5000)
    assert library.look() == KEPT
    library.goes(library.old)
    assert library.look() == -KEPT


def test_a_title_that_goes_for_the_room_is_charged_in_full_though_larger_than_the_room(library):
    library.comes(40)
    assert library.look() == 50
    assert library.look(gone=250) == -200
    assert library.look() == -200
    library.comes(80)
    assert library.look() == -100


def test_once_the_room_is_there_the_credit_ends_and_a_debt_stays_until_enough_came(library):
    film = library.comes(40)
    assert library.look(WHOLE) == 0 == library.look()
    library.goes(film)
    assert library.look(WHOLE) == -40
    library.comes(16)
    assert library.look(WHOLE) == -20 == library.look()


def test_what_comes_while_the_fastest_disk_has_its_room_is_not_kept_for_later(library):
    film = library.comes(40)
    assert library.look(Room(KEPT, 40, False)) == 0
    library.goes(film)
    assert library.look(Room(KEPT, 40, False)) == -40, "but a debt is"


def test_an_added_disk_changes_nothing_of_the_credit(library):
    library.goes(library.found(10))
    library.found(30)
    library.look()
    library.goes(library.old)
    before = library.look()
    library.add_disk("flash")
    library.found(500)

    assert before < 0 and library.look() == before
    assert library.look() == before


def test_what_went_is_charged_at_once_and_once_though_its_file_is_still_on_record(library):
    assert library.look(gone=60) == -60
    library.comes(8)
    assert library.look() == -50
    other = library.comes(80)
    assert library.look() == 50
    assert library.look(gone=80) == -30
    library.goes(other)
    assert library.look() == -30


@pytest.mark.parametrize("note", ["", "{", "[]", '{"credit": "many"}', '{"credit": 50}'])
def test_a_note_that_cannot_be_read_gives_nothing(library, note):
    library.comes(40)
    library.conn.execute("UPDATE eviction_meta SET value = ?", (note,))

    assert library.look() == 0
    library.comes(8)
    assert library.look() == 10


def test_what_came_while_nothing_was_to_go_gives_nothing(library):
    ready.forget(library.conn)
    library.comes(40)

    assert library.look() == 0
