"""Setting up a disk: what is offered, and the folders, Plex and NZBGet it is told of."""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import unicodedata
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.disks import adding, emptying, measuring, plex_folders
from mediaman.domain.engine import adopt_plex, config_store, state
from mediaman.domain.engine.clients.nzbget_setup import SetupNotDone, disk_categories
from mediaman.domain.engine.library import on_disk, parted, places, store, wanted
from mediaman.domain.engine.metadata import refresh
from mediaman.domain.engine.metadata.tmdb import TmdbError
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo
from mediaman.domain.engine.migrate import service
from mediaman.platform.db import open_thread_connection
from mediaman.platform.storage import mounts
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)


class _Plex:
    """Sees each disk under *prefix* in place of its path's *here*."""

    def __init__(self, here: str, prefix: str) -> None:
        self.here, self.prefix = here, prefix
        self.libraries = [
            {"id": "1", "type": "movie", "title": "Films"},
            {"id": "2", "type": "show", "title": "Telly"},
        ]
        self.listed: dict[str, list[str]] = {}
        self.scans: list[tuple[str, str]] = []
        self.movies: list[dict] = []
        self.seasons: list[dict] = []
        self.busy = False

    def scanning(self, library):
        return self.busy

    def get_movie_items(self, library):
        return self.movies

    def get_show_seasons(self, library, *, specials=False):
        return self.seasons

    def get_libraries(self):
        return self.libraries

    def finds_folder(self, path):
        return path.startswith(self.prefix) and os.path.isdir(
            self.here + path.removeprefix(self.prefix)
        )

    def folders(self, library):
        return self.listed.get(library, [])

    def scan(self, library, path):
        self.scans.append((library, path))


@pytest.fixture
def disks(tmp_path):
    return os.path.realpath(tmp_path / "disks")


@pytest.fixture
def garage(disks):
    path = f"{disks}/Garage"
    os.makedirs(f"{path}/Old")
    with open(f"{path}/Old/notes.txt", "w") as file:
        file.write("mine")
    return path


@pytest.fixture
def plex(disks, monkeypatch):
    fake = _Plex(disks, disks)
    monkeypatch.setattr(adding, "_plex", lambda _conn: fake)

    def settle(conn, _plex):
        for row in conn.execute("SELECT * FROM engine_root_folders WHERE plex_path IS NOT NULL"):
            listed = fake.listed.setdefault(row["plex_library_id"], [])
            listed.append(row["plex_path"])

    monkeypatch.setattr(plex_folders, "settle", settle)
    monkeypatch.setattr(measuring, "run", lambda conn, disk, *, stop: True)
    return fake


@pytest.fixture(autouse=True)
def setup(conn, disks, garage, tmp_path, monkeypatch):
    monkeypatch.setattr(mounts, "_MOUNTINFO", str(tmp_path / "none"))
    monkeypatch.setattr(mounts, "candidates", lambda: [garage])
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", disks)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path / "data"))
    for library, kind in (("1", "movie"), ("2", "tv")):
        config_store.set_library_settings(conn, library, kind=kind)


def _steps(conn, disk_id):
    row = conn.execute("SELECT setup FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    return {step: (s["state"], s["code"]) for step, s in json.loads(row["setup"]).items()}


def _nzbget(conn):
    conn.execute(
        "INSERT INTO engine_download_clients (kind, name, url)"
        " VALUES ('nzbget', 'NZBGet', 'http://nzbget.test')"
    )
    conn.commit()


def _old_disk(conn, disks, garage):
    """A disk in use that holds one library's folder, as before disks were shared."""
    os.makedirs(f"{garage}/Movies/Film")
    root = store.add_root_folder(conn, "movie", f"{garage}/Movies", NOW.isoformat())
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
    places.ensure_disks(conn)
    conn.execute("UPDATE engine_disks SET path = ?", (f"{garage}/Movies",))
    conn.commit()
    return places.disks(conn)[0]


def test_a_new_disk_gets_a_folder_for_each_library_and_takes_titles_once_all_is_done(
    conn, garage, plex
):
    disk_id = adding.begin(conn, garage, "Garage")
    assert places.roots_for(conn, "1", "movie") == []

    adding.carry_on(conn, plex, None, now=NOW)

    disk = places.disk(conn, disk_id)
    assert _steps(conn, disk_id) == dict.fromkeys(("folders", "plex", "nzbget"), ("done", None))
    assert (disk.state, disk.shared) == ("in_use", True)
    assert [(r.path, r.library, r.plex_path) for r in disk.roots] == [
        (f"{garage}/films", "1", f"{garage}/films"),
        (f"{garage}/tv", "2", f"{garage}/tv"),
    ]
    assert os.path.isfile(f"{garage}/films/.mediaman-root")
    assert [r.path for r in places.roots_for(conn, "2", "tv")] == [f"{garage}/tv"]
    assert sorted(plex.scans) == [(r.library, r.plex_path) for r in disk.roots]
    assert os.listdir(f"{garage}/Old") == ["notes.txt"]
    assert sorted(os.listdir(f"{garage}/films")) == [".mediaman-root"]


def test_nothing_is_made_where_mediaman_may_not_delete(conn, garage, plex, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f"{garage}/films")

    with pytest.raises(adding.NoLeave) as refused:
        adding.begin(conn, garage, "Garage")

    assert refused.value.folders == [f"{garage}/films", f"{garage}/tv"]
    assert os.listdir(garage) == ["Old"]
    assert places.disks(conn, "adding") == []


def test_leave_that_is_gone_by_the_time_of_the_folders_makes_none(conn, garage, plex, monkeypatch):
    disk_id = adding.begin(conn, garage, "Garage")
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS")

    adding.carry_on(conn, plex, None, now=NOW)

    assert _steps(conn, disk_id)["folders"] == ("failed", "no_leave")
    assert os.listdir(garage) == ["Old"]


def test_a_disk_plex_knows_by_another_path_goes_on_from_what_a_person_types(conn, garage, plex):
    plex.prefix = "/mnt/pool"
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)

    assert _steps(conn, disk_id)["plex"] == ("failed", "plex_cannot_find")
    assert sorted(os.listdir(f"{garage}/films")) == [".mediaman-root"]

    adding.retry(conn, disk_id, "/mnt/pool/Garage")
    adding.carry_on(conn, plex, None, now=NOW)

    assert places.disk(conn, disk_id).state == "in_use"
    assert places.disk(conn, disk_id).roots[1].plex_path == "/mnt/pool/Garage/tv"


def test_a_path_plex_does_not_have_is_the_one_named(conn, garage, plex):
    plex.prefix = "/mnt/pool"
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)

    adding.retry(conn, disk_id, "/mnt/other/Garage")
    adding.carry_on(conn, plex, None, now=NOW)

    row = conn.execute("SELECT setup FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    assert "Plex has no folder /mnt/other/Garage." in json.loads(row["setup"])["plex"]["said"]


def test_a_disk_that_fails_under_the_test_folder_is_not_told_as_plex_being_silent(
    conn, garage, plex, monkeypatch
):
    real = os.mkdir

    def mkdir(path, *args, **kwargs):
        if os.path.basename(path).startswith("mediaman-find-"):
            raise OSError(5, "Input/output error")
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", mkdir)
    disk_id = adding.begin(conn, garage, "Garage")

    adding.carry_on(conn, plex, None, now=NOW)

    assert _steps(conn, disk_id)["plex"] == ("failed", "folder_failed")


def test_an_nzbget_that_has_not_loaded_its_settings_is_asked_again(conn, garage, plex, monkeypatch):
    _nzbget(conn)
    answers = [SetupNotDone("nzbget_unloaded", "Restart NZBGet."), "done"]

    def add_for(_conn, _client, _roots):
        if isinstance(answer := answers.pop(0), Exception):
            raise answer
        return answer

    monkeypatch.setattr(adding, "add_for", add_for)
    disk_id = adding.begin(conn, garage, "Garage")

    adding.carry_on(conn, plex, object(), now=NOW)
    assert _steps(conn, disk_id)["nzbget"] == ("doing", "nzbget_unloaded")
    adding.carry_on(conn, plex, object(), now=NOW)

    assert places.disk(conn, disk_id).state == "in_use"


def test_plex_is_asked_for_a_new_disk_by_the_names_it_has_for_the_others(conn, disks, garage, plex):
    plex.prefix = "/mnt/pool"
    old = _old_disk(conn, disks, f"{disks}/Archive")
    conn.execute(
        "UPDATE engine_root_folders SET plex_path = '/mnt/pool/Archive/Movies' WHERE disk_id = ?",
        (old.id,),
    )
    conn.commit()
    disk_id = adding.begin(conn, garage, "Garage")

    adding.carry_on(conn, plex, None, now=NOW)

    assert places.disk(conn, disk_id).roots[0].plex_path.startswith("/mnt/pool/Garage/")


def test_the_setup_goes_on_by_itself_once_a_paused_nzbget_is_resumed(
    conn, garage, plex, monkeypatch
):
    _nzbget(conn)
    paused = [SetupNotDone("nzbget_paused", "NZBGet's unpacking is paused.")]

    def add_for(_conn, _client, _roots):
        if paused:
            raise paused.pop()
        return "done"

    monkeypatch.setattr(adding, "add_for", add_for)
    disk_id = adding.begin(conn, garage, "Garage")

    adding.carry_on(conn, plex, object(), now=NOW)
    assert _steps(conn, disk_id)["nzbget"] == ("doing", "nzbget_paused")

    adding.carry_on(conn, plex, object(), now=NOW)
    assert places.disk(conn, disk_id).state == "in_use"


def test_a_busy_nzbget_is_waited_for_and_a_refusal_is_told(conn, garage, plex, monkeypatch):
    _nzbget(conn)
    answers = ["busy", "busy", SetupNotDone("nzbget_shut", "NZBGet may not write there.")]

    def add_for(_conn, _client, _roots):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(adding, "add_for", add_for)
    disk_id = adding.begin(conn, garage, "Garage")

    adding.carry_on(conn, plex, object(), now=NOW)
    adding.carry_on(conn, plex, object(), now=NOW.replace(hour=13))

    assert _steps(conn, disk_id)["nzbget"] == ("doing", "nzbget_busy")
    assert places.nzbget_waits(conn, NOW.replace(hour=17))
    assert not places.nzbget_waits(conn, NOW.replace(hour=19))

    adding.carry_on(conn, plex, object(), now=NOW)

    assert _steps(conn, disk_id)["nzbget"] == ("failed", "nzbget_shut")
    assert places.disk(conn, disk_id).state == "adding"


def test_a_disk_in_use_keeps_its_folder_and_is_given_the_missing_ones(conn, disks, garage, plex):
    old = _old_disk(conn, disks, garage)
    assert old.path == f"{garage}/Movies"
    assert [c.disk_id for c in adding.candidates(conn)] == [old.id]

    adding.share(conn, old.id)
    adding.carry_on(conn, plex, None, now=NOW)

    disk = places.disk(conn, old.id)
    assert (disk.path, disk.shared) == (garage, True)
    assert [(r.path, r.library) for r in disk.roots] == [
        (f"{garage}/Movies", "1"),
        (f"{garage}/tv", "2"),
    ]
    assert os.path.isdir(f"{garage}/Movies/Film")
    assert not os.path.exists(f"{garage}/films")


def test_the_only_disk_is_offered_for_everything_while_a_library_has_no_folder_on_it(
    conn, disks, garage, plex
):
    old = _old_disk(conn, disks, garage)  # films alone; TV has no folder anywhere
    insert_settings(conn, plex_libraries='["1", "2"]')
    assert [c.disk_id for c in adding.candidates(conn)] == [old.id]

    os.mkdir(f"{garage}/tv")
    tv = store.add_root_folder(conn, "tv", f"{garage}/tv", NOW.isoformat())
    config_store.set_library_settings(conn, "2", kind="tv", root_folder_id=tv)
    conn.execute("UPDATE engine_root_folders SET disk_id = ?", (old.id,))
    conn.commit()

    assert adding.candidates(conn) == []
    with pytest.raises(adding.Refused):
        adding.share(conn, old.id)

    # Another disk in use has room the libraries could share with it.
    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('Flash', '/disks/Flash', 1, '')"
    )
    conn.commit()
    assert [c.disk_id for c in adding.candidates(conn)] == [old.id]


def test_a_disk_given_as_one_librarys_folder_alone_cannot_be_shared(
    conn, disks, garage, monkeypatch
):
    old = _old_disk(conn, disks, garage)
    monkeypatch.setattr(mounts, "candidates", lambda: [old.path])

    assert [(c.why_not, c.disk_id) for c in adding.candidates(conn)] == [("one_folder", old.id)]
    with pytest.raises(adding.Refused):
        adding.share(conn, old.id)


def test_what_is_offered_leaves_out_mediamans_own_folders_and_says_why_a_disk_is_not(
    conn, disks, tmp_path, monkeypatch
):
    data = str(tmp_path / "data")
    for name in ("Archive", "Flash"):
        os.makedirs(f"{disks}/{name}")
    os.makedirs(data)
    monkeypatch.setattr(mounts, "candidates", lambda: [data, f"{disks}/Archive", f"{disks}/Flash"])
    monkeypatch.setattr(os, "access", lambda path, _mode: not path.endswith("Flash"))

    found = {c.name: c.why_not for c in adding.candidates(conn)}

    assert found == {"Archive": None, "Flash": "read_only"}


def test_a_name_in_use_and_a_folder_not_offered_are_refused(conn, disks, garage, plex):
    _old_disk(conn, disks, f"{disks}/Archive")

    for path, name, code in ((garage, "archive", "name_taken"), ("/etc", "Etc", "not_listed")):
        with pytest.raises(adding.Refused) as refused:
            adding.begin(conn, path, name)
        assert refused.value.code == code


def test_a_library_ticked_later_gets_its_folder_on_each_shared_disk(conn, garage, plex):
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    plex.libraries.append({"id": "3", "type": "movie", "title": "Kids Films"})
    conn.execute("INSERT INTO settings (key, value, encrypted, updated_at) VALUES"
                 " ('plex_libraries', '[\"1\", \"2\", \"3\"]', 0, '')")  # fmt: skip
    conn.commit()

    adding.library_added(conn, "3")

    assert os.path.isdir(f"{garage}/kids-films")
    assert config_store.get_library_settings(conn, "3")["root_folder_id"] is not None
    assert _steps(conn, disk_id)["plex"] == ("todo", None)


def _tick_while_measured(conn, plex, monkeypatch):
    """Have a third library ticked while the disk's speed is measured."""

    def measure(_conn, _disk, *, stop):
        plex.libraries.append({"id": "3", "type": "movie", "title": "Kids Films"})
        conn.execute("INSERT INTO settings (key, value, encrypted, updated_at) VALUES"
                     " ('plex_libraries', '[\"1\", \"2\", \"3\"]', 0, '')")  # fmt: skip
        conn.commit()
        adding.library_added(conn, "3")
        return True

    monkeypatch.setattr(measuring, "run", measure)


def test_a_library_ticked_while_a_disk_is_measured_gets_its_folder_on_it(
    conn, disks, garage, plex, monkeypatch
):
    old = _old_disk(conn, disks, garage)
    adding.share(conn, old.id)
    _tick_while_measured(conn, plex, monkeypatch)

    adding.carry_on(conn, plex, None, now=NOW)

    assert os.path.isdir(f"{garage}/kids-films")
    assert places.disk(conn, old.id).shared

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert _steps(conn, old.id) == dict.fromkeys(("folders", "plex", "nzbget"), ("done", None))
    assert ("3", f"{garage}/kids-films") in plex.scans


def test_a_disk_that_was_mediamans_stays_known_as_that_when_a_library_is_ticked_meanwhile(
    conn, disks, garage, plex, monkeypatch
):
    _was_mediamans(conn, garage)
    adding.begin(conn, garage, "Garage")
    _tick_while_measured(conn, plex, monkeypatch)
    adding.carry_on(conn, plex, None, now=NOW)
    movie, _, elsewhere = _on_record(conn, disks)
    here = f"{garage}/films/Old Harbour/Old Harbour.mkv"
    _film(plex, 7, [elsewhere], [here])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert _to_settle(conn) == [(movie, here)]


def _stopped_while_measured(conn, disks, garage, plex, monkeypatch):
    """A disk that is being shared, stopped while its speed is measured; its id."""
    old = _old_disk(conn, disks, garage)
    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('Media', ?, 1, 'x')",
        (f"{disks}/Media",),
    )
    conn.commit()
    adding.share(conn, old.id)

    def measure(_conn, _disk, *, stop):
        emptying.stop_using(conn, old.id)
        return True

    monkeypatch.setattr(measuring, "run", measure)
    adding.carry_on(conn, plex, None, now=NOW)
    monkeypatch.setattr(measuring, "run", lambda conn, disk, *, stop: True)
    return old.id


def test_stopping_a_disk_while_it_is_measured_holds_and_it_empties(
    conn, disks, garage, plex, monkeypatch
):
    disk_id = _stopped_while_measured(conn, disks, garage, plex, monkeypatch)
    assert places.disk(conn, disk_id).state == "emptying"

    adding.carry_on(conn, plex, None, now=NOW)
    emptying.carry_on(conn, "k", now=NOW)

    assert places.disk(conn, disk_id).state == "empty"


def test_a_disk_kept_after_being_stopped_while_measured_ends_its_setup(
    conn, disks, garage, plex, monkeypatch
):
    disk_id = _stopped_while_measured(conn, disks, garage, plex, monkeypatch)

    emptying.keep_using(conn, disk_id)
    adding.carry_on(conn, plex, None, now=NOW)

    disk = places.disk(conn, disk_id)
    assert (disk.state, disk.shared) == ("in_use", True)
    assert disk_id not in adding.unended(conn)


def _stopped(conn, garage, plex, *, emptied=False):
    """A disk that serves every library, being emptied or already empty; its id."""
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('M', '/m', 1, '')"
    )
    conn.commit()
    emptying.stop_using(conn, disk_id)
    if emptied:
        emptying.carry_on(conn, "k", now=NOW)
        assert places.disk(conn, disk_id).state == "empty"
    return disk_id


@pytest.mark.parametrize(
    ("emptied", "take_back"),
    [(False, emptying.keep_using), (True, emptying.use_again)],
    ids=["kept", "used again"],
)
def test_a_library_ticked_while_a_disk_is_out_of_use_gets_its_folder_once_it_is_back(
    conn, garage, plex, emptied, take_back
):
    disk_id = _stopped(conn, garage, plex, emptied=emptied)
    plex.libraries.append({"id": "3", "type": "movie", "title": "Kids Films"})
    conn.execute("INSERT INTO settings (key, value, encrypted, updated_at) VALUES"
                 " ('plex_libraries', '[\"1\", \"2\", \"3\"]', 0, '')")  # fmt: skip
    conn.commit()
    adding.library_added(conn, "3")

    take_back(conn, disk_id)
    adding.carry_on(conn, plex, None, now=NOW)

    assert os.path.isdir(f"{garage}/kids-films")
    assert _steps(conn, disk_id) == dict.fromkeys(("folders", "plex", "nzbget"), ("done", None))
    assert [r.path for r in places.roots_for(conn, "3", "movie")] == [f"{garage}/kids-films"]


def test_a_disk_taken_back_with_nothing_missing_takes_titles_at_once_and_is_not_set_up_again(
    conn, garage, plex
):
    disk_id = _stopped(conn, garage, plex)

    emptying.keep_using(conn, disk_id)

    assert [r.path for r in places.roots_for(conn, "1", "movie")] == [f"{garage}/films"]
    assert disk_id not in adding.unended(conn)


def test_a_library_added_to_a_disk_does_not_wait_for_another_ones_missing_folder(
    conn, garage, plex, monkeypatch
):
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    os.rename(f"{garage}/films", f"{garage}/movies")
    plex.listed = {"1": [f"{garage}/movies"]}
    plex.scans.clear()
    plex.libraries.append({"id": "3", "type": "show", "title": "Cartoons"})
    config_store.set_library_settings(conn, "3", kind="tv")

    def settle(conn, _plex):
        # The missing folder is not put back.
        plex.listed |= {"2": [f"{garage}/tv"], "3": [f"{garage}/cartoons"]}

    monkeypatch.setattr(plex_folders, "settle", settle)

    adding.library_added(conn, "3")
    adding.carry_on(conn, plex, None, now=NOW)

    assert _steps(conn, disk_id) == dict.fromkeys(("folders", "plex", "nzbget"), ("done", None))
    assert plex.scans == [("3", f"{garage}/cartoons")]


def test_a_folder_a_later_library_may_not_have_stands_on_the_disks_row(
    conn, garage, plex, monkeypatch
):
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    plex.libraries.append({"id": "3", "type": "movie", "title": "Kids Films"})
    config_store.set_library_settings(conn, "3", kind="movie")
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS")

    adding.library_added(conn, "3")

    assert _steps(conn, disk_id)["folders"] == ("failed", "no_leave")
    assert not os.path.exists(f"{garage}/kids-films")


def test_the_categories_a_disk_had_go_on_being_looked_at_while_more_are_waited_for(
    conn, disks, garage, plex, monkeypatch
):
    old = _old_disk(conn, disks, garage)
    _nzbget(conn)
    monkeypatch.setattr(adding, "add_for", lambda *_: "busy")
    adding.share(conn, old.id)
    adding.carry_on(conn, plex, object(), now=NOW)
    conn.execute("UPDATE engine_root_folders SET category = 'Cat-' || id")
    conn.commit()

    assert [r.id for r in disk_categories(conn)] == [old.roots[0].id]


def test_with_no_shared_disk_a_library_takes_the_folder_plex_has_it_in(conn, garage, plex):
    conn.execute("INSERT INTO settings (key, value, encrypted, updated_at) VALUES"
                 " ('setup_plex_locations', ?, 0, '')",
                 (json.dumps({"1": [f"{garage}/Old"]}),))  # fmt: skip
    conn.commit()

    adding.library_added(conn, "1")

    root = config_store.get_library_settings(conn, "1")["root_folder_id"]
    assert [r["path"] for r in store.list_root_folders(conn) if r["id"] == root] == [
        f"{garage}/Old"
    ]


def _places_for(conn, garage):
    """Whether films and shows may each go to a folder of the Garage."""
    return [
        any(r.path.startswith(garage) for r in places.roots_for(conn, library, kind))
        for library, kind in (("1", "movie"), ("2", "tv"))
    ]


def test_a_disk_in_use_goes_on_taking_films_while_nzbget_is_waited_for(
    conn, disks, garage, plex, monkeypatch
):
    old = _old_disk(conn, disks, garage)
    _nzbget(conn)
    answers = ["busy", "done"]
    monkeypatch.setattr(adding, "add_for", lambda *_: answers.pop(0))
    adding.share(conn, old.id)

    adding.carry_on(conn, plex, object(), now=NOW)
    assert _places_for(conn, garage) == [True, False]

    adding.carry_on(conn, plex, object(), now=NOW)
    assert _places_for(conn, garage) == [True, True]


def test_a_step_that_failed_holds_back_the_new_folders_alone_and_for_good(
    conn, disks, garage, plex
):
    old = _old_disk(conn, disks, garage)
    plex.prefix = "/mnt/pool"
    adding.share(conn, old.id)
    adding.carry_on(conn, plex, None, now=NOW)

    assert _steps(conn, old.id)["plex"] == ("failed", "plex_cannot_find")
    assert _places_for(conn, garage) == [True, False]

    plex.libraries.append({"id": "3", "type": "movie", "title": "Kids Films"})
    config_store.set_library_settings(conn, "3", kind="movie")
    adding.library_added(conn, "3")

    assert _places_for(conn, garage) == [True, False]
    assert places.roots_for(conn, "3", "movie") == []


def _write(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(b"film")


def _listed(versions):
    return [[{"path": path, "size": 4} for path in version] for version in versions]


def _film(plex, tmdb_id, *versions):
    """Have Plex list a film with *versions*, each the paths of its files, which are written."""
    for path in (path for version in versions for path in version):
        _write(path)
    plex.movies.append(
        {
            "title": os.path.basename(os.path.dirname(versions[0][0])),
            "tmdb_id": tmdb_id,
            "year": 2019,
            "added_at": NOW,
            "tracked_files": [file for version in _listed(versions) for file in version],
            "versions": _listed(versions),
        }
    )


def test_films_a_disk_has_already_are_recorded_once_plex_has_read_it(conn, garage, plex):
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _film(plex, 7, [f"{garage}/films/Old Harbour/Old Harbour.mkv"])
    _film(plex, None, [f"{garage}/films/Home Video/Home Video.mkv"])

    plex.busy = True
    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0
    plex.busy = False
    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=2))

    found = conn.execute(
        "SELECT m.tmdb_id, p.path FROM engine_movies m"
        " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = m.file_id"
    ).fetchall()
    assert [tuple(r) for r in found] == [(7, f"{garage}/films/Old Harbour/Old Harbour.mkv")]
    assert os.path.isfile(f"{garage}/films/Home Video/Home Video.mkv")
    assert places.disk(conn, disk_id).state == "in_use"
    assert not conn.execute("SELECT 1 FROM engine_meta WHERE key LIKE 'disks:record:%'").fetchone()


def _was_mediamans(conn, garage, *, another=False):
    """The disk has a library folder of this mediaman's from before, or of *another*."""
    os.makedirs(f"{garage}/films")
    with open(f"{garage}/films/.mediaman-root", "w") as file:
        file.write("0123456789abcdef")
    if not another:
        conn.execute("INSERT INTO engine_meta VALUES ('library_word:0123456789abcdef', '')")
        conn.commit()


def _on_record(conn, disks):
    """A film with its file on another disk: its id, its file's and that one's path."""
    root = store.add_root_folder(conn, "movie", f"{disks}/Media/films", NOW.isoformat())
    movie = store.add_movie(
        conn,
        tmdb_id=7,
        title="Old Harbour",
        now=NOW.isoformat(),
        plex_library_id="1",
        root_folder_id=root,
        path="Old Harbour",
    )
    file = store.add_movie_file(conn, movie, "Old Harbour.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    return movie, file, f"{disks}/Media/films/Old Harbour/Old Harbour.mkv"


def _to_settle(conn):
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT p.slot_id, f.path FROM engine_parted_files p"
            " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
        )
    ]


@pytest.mark.parametrize("before", ["this mediaman's", "another's", ""])
def test_a_second_copy_is_settled_only_on_a_disk_that_was_mediamans(
    conn, disks, garage, plex, before
):
    if before:
        _was_mediamans(conn, garage, another=before == "another's")
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    movie, current, elsewhere = _on_record(conn, disks)
    here = f"{garage}/films/Old Harbour/Old Harbour.mkv"
    _film(plex, 7, [elsewhere], [here])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert conn.execute("SELECT file_id FROM engine_movies").fetchone()[0] == current
    assert _to_settle(conn) == ([(movie, here)] if before == "this mediaman's" else [])


def test_a_disk_whose_setup_failed_half_way_is_not_taken_for_one_that_was_mediamans(
    conn, disks, garage, plex, monkeypatch
):
    made = adding._make_folder

    def fails_at_tv(conn, disk_id, library_id, library, folder):
        if library_id == "2":
            raise OSError("broken")
        made(conn, disk_id, library_id, library, folder)

    disk_id = adding.begin(conn, garage, "Garage")
    monkeypatch.setattr(adding, "_make_folder", fails_at_tv)
    adding.carry_on(conn, plex, None, now=NOW)
    assert os.path.isfile(f"{garage}/films/.mediaman-root")
    monkeypatch.setattr(adding, "_make_folder", made)
    adding.retry(conn, disk_id)
    adding.carry_on(conn, plex, None, now=NOW)
    _, _, elsewhere = _on_record(conn, disks)
    _film(plex, 7, [elsewhere], [f"{garage}/films/Old Harbour/Old Harbour.mkv"])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert places.disk(conn, disk_id).state == "in_use"
    assert _to_settle(conn) == []


@pytest.mark.parametrize(
    "versions",
    [[["cd1", "cd2"]], [["2160p"], ["1080p"]]],
    ids=["one-version-in-parts", "two-versions"],
)
def test_only_a_version_that_is_one_file_and_the_only_one_there_is_a_second_copy(
    conn, disks, garage, plex, versions
):
    _was_mediamans(conn, garage)
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _, current, elsewhere = _on_record(conn, disks)
    folder = f"{garage}/films/Old Harbour"
    here = [[f"{folder}/Old Harbour - {name}.mkv" for name in names] for names in versions]
    _film(plex, 7, [elsewhere], *here)

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert conn.execute("SELECT file_id FROM engine_movies").fetchone()[0] == current
    assert _to_settle(conn) == []


def _season(plex, *episodes):
    """Have Plex list a season whose episodes have these versions, and write their files."""
    for path in {path for versions in episodes for version in versions for path in version}:
        _write(path)
    files = {f["path"]: f for versions in episodes for v in _listed(versions) for f in v}
    plex.seasons.append(
        {
            "show_title": "Orbit Seven",
            "show_rating_key": "90",
            "season_number": 1,
            "tmdb_id": 9,
            "tvdb_id": None,
            "year": 2019,
            "added_at": NOW,
            "tracked_files": list(files.values()),
            "episodes": [
                {
                    "key": f"9{number}",
                    "number": number,
                    "path": min(path for version in versions for path in version),
                    "versions": _listed(versions),
                }
                for number, versions in enumerate(episodes, 1)
            ],
        }
    )


def _show(conn, folder, episodes):
    root = store.add_root_folder(conn, "tv", folder, NOW.isoformat())
    series = store.add_series(
        conn,
        tmdb_id=9,
        title="Orbit Seven",
        now=NOW.isoformat(),
        plex_library_id="2",
        root_folder_id=root,
        path="Orbit Seven",
    )
    store.add_season(conn, series, 1)
    aired = (NOW - timedelta(days=400)).isoformat()
    return series, [
        store.add_episode(conn, series, 1, number, air_date_utc=aired)
        for number in range(1, episodes + 1)
    ]


def test_of_episodes_only_whole_files_plex_lists_beside_the_one_on_record_are_copies(
    conn, disks, garage, plex
):
    _was_mediamans(conn, garage)
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _, slots = _show(conn, f"{disks}/Media/tv", 5)
    names = [f"Season 1/Orbit Seven S01E0{number}.mkv" for number in range(1, 6)]
    for slot, name in zip(slots, names, strict=True):
        store.add_episode_file(conn, slot, name, NOW.isoformat(), size_bytes=4)
    conn.commit()
    there = [[f"{disks}/Media/tv/Orbit Seven/{name}"] for name in names]
    here = f"{garage}/tv/Orbit Seven/Season 1/Orbit Seven"
    two = f"{here} S01E03E04.mkv"
    _season(
        plex,
        [there[0], [f"{here} S01E01 - pt1.mkv", f"{here} S01E01 - pt2.mkv"]],
        [there[1], [f"{here} S01E02 720p.mkv"], [f"{here} S01E02 1080p.mkv"]],
        [there[2], [two]],
        [there[3], [two]],
        [[f"{here} S01E05.mkv"]],
    )

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert sorted(_to_settle(conn)) == [(slots[2], two), (slots[3], two)]


def _came_back_with(conn, disks, garage, plex, *, files, followed=True):
    """A season of two aired episodes and one to come left with its disk, and Plex lists the first
    *files* of them on the disk that is being added."""
    _was_mediamans(conn, garage)
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    series, slots = _show(conn, f"{disks}/Media/tv", 2)
    for number, slot in enumerate(slots, 1):
        store.add_episode_file(conn, slot, f"S01E0{number}.mkv", NOW.isoformat(), size_bytes=4)
    store.add_episode(conn, series, 1, 3, air_date_utc=(NOW + timedelta(days=9)).isoformat())
    conn.execute("UPDATE engine_seasons SET monitored = ?", (followed,))
    parted.part(conn, "episode", slots, "gone", evicted_at=NOW.isoformat())
    wanted._evict_season(conn, series, 1, NOW.isoformat(), None)
    conn.commit()
    here = f"{garage}/tv/Orbit Seven/Season 1/Orbit Seven"
    _season(plex, *([[f"{here} S01E0{number}.mkv"]] for number in range(1, files + 1)))


def _wanted(conn):
    """Whether the season is followed, and the numbers of the episodes that are wanted."""
    rows = conn.execute("SELECT episode_number FROM engine_episodes WHERE monitored ORDER BY 1")
    season = conn.execute("SELECT monitored FROM engine_seasons").fetchone()
    return season[0], [row[0] for row in rows]


def _silent(root, _sizes):
    raise on_disk.DiskSilent(root)


def _broken(*_args, **_kwargs):
    raise RuntimeError("no answer")


@pytest.mark.parametrize(
    ("name", "fails"),
    [("_unusable", _silent), ("adopt_from_plex", _broken)],
    ids=["disk-silent", "reading-broken-off"],
)
def test_a_season_that_came_back_is_followed_again_once_a_later_reading_has_its_files(
    conn, disks, garage, plex, monkeypatch, name, fails
):
    _came_back_with(conn, disks, garage, plex, files=2)
    with monkeypatch.context() as patch:
        patch.setattr(adopt_plex, name, fails)
        adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))
    assert _wanted(conn) == (0, [])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=2))

    assert _wanted(conn) == (1, [1, 2, 3])


def test_a_season_that_came_back_in_part_has_nothing_wanted(conn, disks, garage, plex):
    _came_back_with(conn, disks, garage, plex, files=1)

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert conn.execute("SELECT COUNT(file_id) FROM engine_episodes").fetchone()[0] == 1
    assert _wanted(conn) == (0, [])


@pytest.mark.parametrize("asked", [False, True], ids=["evicted", "asked-for"])
def test_what_was_done_with_a_season_since_it_came_back_stands(
    conn, disks, garage, plex, monkeypatch, asked
):
    _came_back_with(conn, disks, garage, plex, files=2, followed=not asked)
    with monkeypatch.context() as patch:
        patch.setattr(adopt_plex, "_unusable", _silent)
        adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))
    if asked:
        conn.execute("UPDATE engine_seasons SET monitored = 1")
    else:
        series = conn.execute("SELECT id FROM engine_series").fetchone()[0]
        wanted._evict_season(conn, series, 1, NOW.isoformat(), None)
        conn.execute("UPDATE engine_episodes SET air_date_utc = '2030-01-01T00:00:00+00:00'")
        plex.seasons.clear()
    conn.commit()

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=2))

    assert _wanted(conn)[0] == asked


class _Tmdb:
    """Answers once *fails* is off; how often it was asked."""

    fails, asked = True, 0

    def movie(self, tmdb_id):
        self.asked += 1
        if self.fails:
            raise TmdbError("no answer")
        return None


@pytest.fixture
def tmdb(monkeypatch):
    fake = _Tmdb()
    monkeypatch.setattr(service, "tmdb_client", lambda _conn, _key: fake)
    return fake


def test_a_film_tmdb_could_not_be_read_for_is_recorded_once_it_can(conn, garage, plex, tmdb):
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _film(plex, 7, [f"{garage}/films/Old Harbour/Old Harbour.mkv"])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))
    assert tmdb.asked == 1
    tmdb.fails = False
    for minute in range(2, 5):
        adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=minute))

    assert conn.execute("SELECT tmdb_id FROM engine_movies").fetchone()[0] == 7


def test_what_cannot_be_read_for_a_week_is_tried_ever_more_rarely_and_then_no_more(
    conn, garage, plex, tmdb
):
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _film(plex, 7, [f"{garage}/films/Old Harbour/Old Harbour.mkv"])

    for hour in range(1, 8 * 24):
        adding.carry_on(conn, plex, None, now=NOW + timedelta(hours=hour))
    tried = tmdb.asked
    adding.carry_on(conn, plex, None, now=NOW + timedelta(days=30))

    assert 5 < tried < 15
    assert tmdb.asked == tried


def test_a_title_still_unread_when_the_week_ends_is_logged_then_and_once(
    conn, garage, plex, tmdb, caplog
):
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _film(plex, 7, [f"{garage}/films/Old Harbour/Old Harbour.mkv"])

    def told():
        return [r.getMessage() for r in caplog.records if "disks.title_left_out" in r.getMessage()]

    for day in (1, 3, 6):
        adding.carry_on(conn, plex, None, now=NOW + timedelta(days=day))
    assert told() == []
    for day in (9, 12):
        adding.carry_on(conn, plex, None, now=NOW + timedelta(days=day))

    assert len(told()) == 1
    assert "Old Harbour" in told()[0] and "TMDB could not be read for it" in told()[0]


def test_what_the_reading_at_setup_left_for_another_stays_known(conn, garage, plex):
    kept = {
        "plex_reading_missing": '{"1": 3, "8": 2}',
        "plex_reading_owed": '{"8": {"/disks/Media/films": "2026-02-27T12:00:00+00:00"}}',
    }
    conn.executemany("INSERT INTO engine_meta (key, value) VALUES (?, ?)", kept.items())
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _film(plex, 7, [f"{garage}/films/Old Harbour/Old Harbour.mkv"])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert conn.execute("SELECT 1 FROM engine_movies WHERE file_id").fetchone()
    rows = conn.execute("SELECT key, value FROM engine_meta WHERE key LIKE 'plex_reading_%'")
    assert {row["key"]: row["value"] for row in rows} == kept


def _sync(fake):
    """``plex_folders.settle`` that also leaves out the folders of a disk that is emptied."""

    def settle(conn, _plex):
        rows = conn.execute(
            "SELECT r.plex_library_id AS library, r.plex_path, d.state FROM engine_root_folders r"
            " JOIN engine_disks d ON d.id = r.disk_id WHERE r.plex_path IS NOT NULL"
        ).fetchall()
        for row in rows:
            listed = fake.listed.setdefault(row["library"], [])
            if row["state"] == "empty":
                fake.listed[row["library"]] = [f for f in listed if f != row["plex_path"]]
            elif row["plex_path"] not in listed:
                listed.append(row["plex_path"])

    return settle


@pytest.mark.parametrize("during", ["plex", "measuring"])
def test_a_disk_given_up_while_a_step_runs_stays_given_up(
    conn, db_path, garage, plex, monkeypatch, during
):
    settle = _sync(plex)
    presses: list[threading.Thread] = []
    stopped: list[bool] = []
    disk_id = adding.begin(conn, garage, "Garage")

    def press():
        with contextlib.closing(open_thread_connection(str(db_path))) as own:
            adding.give_up(own, plex, disk_id)

    def pressed():
        presses.append(threading.Thread(target=press))
        presses[0].start()

    def slow_settle(conn, plex_):
        if during != "plex" or presses:
            return settle(conn, plex_)
        # As the real one: what it is to add is read first, and Plex is told a while later.
        rows = conn.execute("SELECT plex_library_id, plex_path FROM engine_root_folders").fetchall()
        pressed()
        # Long enough to be done, were it not held back until the step is.
        presses[0].join(0.3)
        for library, path in rows:
            plex.listed.setdefault(library, []).append(path)

    def slow_measure(_conn, _disk, *, stop):
        if during == "measuring":
            pressed()
            for _ in range(300):
                if stop():
                    stopped.append(True)
                    return False
                time.sleep(0.01)
        return True

    monkeypatch.setattr(plex_folders, "settle", slow_settle)
    monkeypatch.setattr(measuring, "run", slow_measure)

    adding.carry_on(conn, plex, None, now=NOW)
    presses[0].join(5)

    assert conn.execute("SELECT COUNT(*) FROM engine_disks").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 0
    assert not any(plex.listed.values())
    assert (
        conn.execute("SELECT 1 FROM engine_meta WHERE key LIKE 'disks:record:%'").fetchone() is None
    )
    assert os.listdir(garage) == ["Old"]
    # A measurement takes minutes, and the press does not wait for it.
    assert during != "measuring" or stopped


def test_giving_up_takes_only_what_mediaman_made_off_the_disk(conn, garage, plex, monkeypatch):
    plex.prefix = "/mnt/pool"
    os.makedirs(f"{garage}/films/Film")
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    os.makedirs(f"{garage}/films/.mediaman-incoming/mm-movies")
    os.mkdir(f"{garage}/tv/mediaman-find-left")

    adding.give_up(conn, plex, disk_id)

    assert sorted(os.listdir(garage)) == ["Old", "films"]
    assert os.listdir(f"{garage}/films") == ["Film"]


def test_an_unplugged_disk_is_given_up_and_keeps_what_is_on_it(conn, garage, plex):
    plex.prefix = "/mnt/pool"
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    os.rename(garage, f"{garage}-away")

    adding.give_up(conn, plex, disk_id)

    assert places.disks(conn, "adding") == []
    assert os.path.isfile(f"{garage}-away/films/.mediaman-root")


def test_a_disk_that_is_ready_by_then_is_not_given_up(conn, garage, plex):
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)

    with pytest.raises(adding.Refused):
        adding.give_up(conn, plex, disk_id)

    assert places.disk(conn, disk_id).state == "in_use"
    assert os.path.isfile(f"{garage}/films/.mediaman-root")


def _every_one(_file, _profile):
    """Every file that is looked at is short of what is sought."""
    return True


def _sought(conn):
    """How many films and episodes mediaman would search for."""
    return (
        len(wanted.wanted_movies(conn, _every_one)),
        len(wanted.wanted_episodes(conn, _every_one)),
    )


class _ShowTmdb:
    """Knows one show, by any id: a season of two aired episodes, and *more* seasons. *meanwhile*
    is done while it is asked."""

    more = 0
    title = "Orbit Seven"

    def meanwhile(self):
        pass

    def series(self, tmdb_id):
        self.meanwhile()
        aired = (NOW - timedelta(days=400)).isoformat()
        seasons = tuple(
            SeasonInfo(
                season,
                tuple(
                    EpisodeInfo(season, n, air_date_utc=aired, tmdb_episode_id=100 * season + n)
                    for n in (1, 2)
                ),
            )
            for season in range(1, 2 + self.more)
        )
        return SeriesInfo(tmdb_id=tmdb_id, title=self.title, seasons=seasons)

    def movie(self, tmdb_id):
        return None

    def named(self, name):
        return []


@pytest.fixture
def show_tmdb(monkeypatch):
    fake = _ShowTmdb()
    monkeypatch.setattr(service, "tmdb_client", lambda _conn, _key: fake)
    return fake


def _in_use(conn, garage, plex):
    """The disk is set up, every library follows everything, and its files are yet to be read."""
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    conn.execute("UPDATE engine_library_settings SET monitor_new = 'all'")
    conn.commit()


def _root(conn, path):
    return conn.execute("SELECT id FROM engine_root_folders WHERE path = ?", (path,)).fetchone()[0]


def test_a_show_plex_names_by_another_id_is_not_recorded_a_second_time(
    conn, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    name = "Orbit Seven/Season 1/Orbit Seven S01E01.mkv"
    series = store.add_series(
        conn,
        tmdb_id=9,
        title="Orbit Seven",
        now=NOW.isoformat(),
        plex_library_id="2",
        root_folder_id=_root(conn, f"{garage}/tv"),
        path="Orbit Seven",
    )
    slot = store.add_episode(conn, series, 1, 1, monitored=0)
    store.add_episode_file(conn, slot, name.removeprefix("Orbit Seven/"), NOW.isoformat())
    conn.commit()
    _season(plex, [[f"{garage}/tv/{name}"]])
    plex.seasons[0]["tmdb_id"] = 900

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert [r[0] for r in conn.execute("SELECT tmdb_id FROM engine_series")] == [9]
    assert _sought(conn) == (0, 0)


def test_a_film_plex_names_by_another_id_is_not_recorded_a_second_time(conn, garage, plex):
    _in_use(conn, garage, plex)
    path = f"{garage}/films/Old Harbour/Old Harbour.mkv"
    movie = store.add_movie(
        conn,
        tmdb_id=7,
        title="Old Harbour",
        now=NOW.isoformat(),
        root_folder_id=_root(conn, f"{garage}/films"),
        path="Old Harbour",
        monitored=0,
    )
    store.add_movie_file(conn, movie, "Old Harbour.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    _film(plex, 700, [path])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert [r[0] for r in conn.execute("SELECT tmdb_id FROM engine_movies")] == [7]
    assert _sought(conn) == (0, 0)


def test_nothing_more_is_sought_of_what_a_disk_brought_until_it_is_asked_for(
    conn, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _film(plex, 7, [f"{garage}/films/Old Harbour/Old Harbour.720p.WEB-DL.mkv"])
    _season(plex, [[f"{garage}/tv/Orbit Seven/Season 1/Orbit Seven S01E01.720p.WEB-DL.mkv"]])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert conn.execute("SELECT COUNT(*) FROM engine_file_places").fetchone()[0] == 2
    assert _sought(conn) == (0, 0)
    series = conn.execute("SELECT id FROM engine_series").fetchone()[0]
    show_tmdb.more = 1
    sources = refresh.RefreshSources(tmdb=show_tmdb)
    assert refresh.refresh_title(conn, "series", series, NOW + timedelta(days=1), sources)
    assert len(store.list_episodes(conn, series)) == 4
    assert _sought(conn) == (0, 0)

    wanted.want(conn, "series", series, [1])
    movie = conn.execute("SELECT id FROM engine_movies").fetchone()[0]
    wanted.want(conn, "movie", movie)

    # The film and the episode that is here for a better copy, and the one that is not.
    assert _sought(conn) == (1, 2)


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_a_title_that_left_the_library_stays_gone_when_the_file_is_anothers(
    conn, garage, plex, show_tmdb, kind
):
    _in_use(conn, garage, plex)
    gone = {"title": "Old Harbour", "now": NOW.isoformat(), "tmdb_id": 900}
    theirs = {"title": "Orbit Seven", "now": NOW.isoformat(), "tmdb_id": 9, "path": "Orbit Seven"}
    if kind == "movie":
        root = _root(conn, f"{garage}/films")
        other = store.add_movie(conn, root_folder_id=root, monitored=0, **theirs)
        store.add_movie_file(conn, other, "Orbit Seven.mkv", NOW.isoformat(), size_bytes=4)
        store.add_movie(conn, root_folder_id=root, **gone)
        conn.execute(
            "UPDATE engine_movies SET evicted_at = ? WHERE tmdb_id = 900", (NOW.isoformat(),)
        )
        _film(plex, 900, [f"{garage}/films/Orbit Seven/Orbit Seven.mkv"])
    else:
        root = _root(conn, f"{garage}/tv")
        other = store.add_series(conn, root_folder_id=root, **theirs)
        slot = store.add_episode(conn, other, 1, 1, monitored=0)
        store.add_episode_file(conn, slot, "S01E01.mkv", NOW.isoformat(), size_bytes=4)
        series = store.add_series(conn, root_folder_id=root, path="Old Harbour", **gone)
        store.add_episode(conn, series, 1, 1, air_date_utc=NOW.isoformat())
        wanted._evict_season(conn, series, 1, NOW.isoformat(), None)
        _season(plex, [[f"{garage}/tv/Orbit Seven/S01E01.mkv"]])
        plex.seasons[0]["tmdb_id"] = 900
    conn.commit()

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    table = "engine_movies" if kind == "movie" else "engine_seasons"
    assert conn.execute(f"SELECT COUNT(evicted_at) FROM {table}").fetchone()[0] == 1
    assert _sought(conn) == (0, 0)


def _recorded(conn, table):
    """Each film or episode with its file, and how many files and parted ones there are."""
    files = "engine_movie_files" if table == "engine_movies" else "engine_episode_files"
    slots = [tuple(r) for r in conn.execute(f"SELECT id, file_id, monitored FROM {table}")]
    (count,) = conn.execute(f"SELECT COUNT(*) FROM {files}").fetchone()
    (parted_,) = conn.execute("SELECT COUNT(*) FROM engine_parted_files").fetchone()
    return sorted(slots), count, parted_


def test_a_film_file_plex_lists_under_two_tracked_films_is_a_second_copy_of_neither(
    conn, disks, garage, plex
):
    _was_mediamans(conn, garage)
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    root = store.add_root_folder(conn, "movie", f"{disks}/Media/films", NOW.isoformat())
    for tmdb_id, name in ((7, "Old Harbour"), (8, "Old Harbour"), (9, "Long Field")):
        movie = store.add_movie(
            conn, tmdb_id=tmdb_id, title=name, now=NOW.isoformat(), root_folder_id=root, path=name
        )
        store.add_movie_file(conn, movie, f"{tmdb_id}.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    before = _recorded(conn, "engine_movies")
    shared, own = (f"{garage}/films/{n}/{n}.mkv" for n in ("Old Harbour", "Long Field"))
    for tmdb_id, name, here in (
        (7, "Old Harbour", shared),
        (8, "Old Harbour", shared),
        (9, "Long Field", own),
    ):
        _film(plex, tmdb_id, [f"{disks}/Media/films/{name}/{tmdb_id}.mkv"], [here])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    slots, files, parted_ = _recorded(conn, "engine_movies")
    assert (slots, files, parted_) == (before[0], before[1] + 1, 1)
    assert [path for _, path in _to_settle(conn)] == [own]
    assert os.path.isfile(shared)


def test_an_episode_file_plex_lists_under_two_tracked_shows_is_a_second_copy_of_neither(
    conn, disks, garage, plex
):
    _was_mediamans(conn, garage)
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    root = store.add_root_folder(conn, "tv", f"{disks}/Media/tv", NOW.isoformat())
    for tmdb_id, name in ((9, "Orbit Seven"), (10, "Orbit Seven"), (11, "Long Field")):
        series = store.add_series(
            conn, tmdb_id=tmdb_id, title=name, now=NOW.isoformat(), root_folder_id=root, path=name
        )
        slot = store.add_episode(conn, series, 1, 1)
        store.add_episode_file(conn, slot, f"{tmdb_id}.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    before = _recorded(conn, "engine_episodes")
    shared, own = (f"{garage}/tv/{n}/{n} S01E01.mkv" for n in ("Orbit Seven", "Long Field"))
    for tmdb_id, name, here in (
        (9, "Orbit Seven", shared),
        (10, "Orbit Seven", shared),
        (11, "Long Field", own),
    ):
        _season(plex, [[f"{disks}/Media/tv/{name}/{tmdb_id}.mkv"], [here]])
        plex.seasons[-1] |= {"tmdb_id": tmdb_id, "show_rating_key": str(tmdb_id)}

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    slots, files, parted_ = _recorded(conn, "engine_episodes")
    assert (slots, files, parted_) == (before[0], before[1] + 1, 1)
    assert [path for _, path in _to_settle(conn)] == [own]
    assert not conn.execute("SELECT 1 FROM engine_meta WHERE key LIKE 'disks:record:%'").fetchone()


def _follows_from(conn, folder):
    """Make *folder* the shows library's first root folder, the added disk's another."""
    conn.execute(
        "UPDATE engine_library_settings SET root_folder_id = ? WHERE plex_library_id = '2'",
        (_root(conn, folder),),
    )
    conn.commit()


def _tracked_show(conn, folder, *, tmdb_id=9, title="Orbit Seven", tvdb_id=70, path=None, files=()):
    """A show followed in the root folder *folder*, with two aired episodes and *files* of the
    first of them, below its own folder. Returns its id and its episodes'."""
    now = NOW.isoformat()
    root = conn.execute("SELECT id FROM engine_root_folders WHERE path = ?", (folder,)).fetchone()
    series = store.add_series(
        conn,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        title=title,
        now=now,
        plex_library_id="2",
        root_folder_id=root[0] if root else store.add_root_folder(conn, "tv", folder, now),
        path=path or title,
    )
    aired = (NOW - timedelta(days=400)).isoformat()
    slots = [store.add_episode(conn, series, 1, n, air_date_utc=aired) for n in (1, 2)]
    for slot, name in zip(slots, files, strict=False):
        store.add_episode_file(conn, slot, name, now, size_bytes=4)
    conn.commit()
    return series, slots


def _downloading(conn, series, episode):
    grab = state.begin_grab(
        conn,
        tracking_id="t1",
        kind="tv",
        title_id=series,
        release_title="R",
        origin="press",
        now=NOW.isoformat(),
        episode_ids=[episode],
    )
    state.set_grab_state(conn, grab, "downloading", NOW.isoformat())
    return grab


def _named(plex, tmdb_id, title="Orbit Seven", tvdb_id=70):
    """Have Plex name the season it listed last so."""
    plex.seasons[-1] |= {
        "tmdb_id": tmdb_id,
        "tvdb_id": tvdb_id,
        "show_title": title,
        "show_rating_key": str(tmdb_id),
    }


def _filed(conn):
    """Each show by its TMDB id, with its episodes' numbers and where their files are."""
    rows = conn.execute(
        "SELECT s.tmdb_id, e.episode_number, p.path FROM engine_episodes e"
        " JOIN engine_series s ON s.id = e.series_id"
        " LEFT JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = e.file_id"
        " ORDER BY s.tmdb_id, e.episode_number"
    )
    return [tuple(row) for row in rows]


def _read(conn, plex):
    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))


def test_a_show_plex_names_by_another_id_takes_its_files_on_the_added_disk(
    conn, disks, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{disks}/Media/tv", files=["S01E01.mkv"])
    _follows_from(conn, f"{disks}/Media/tv")
    first, second = (
        f"{disks}/Media/tv/Orbit Seven/S01E01.mkv",
        f"{garage}/tv/Orbit Seven/S01E02.mkv",
    )
    _season(plex, [[first]], [[second]])
    _named(plex, 900)

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, first), (9, 2, second)]


def test_a_show_of_another_name_is_its_own_though_it_has_the_same_tvdb_id(
    conn, disks, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{disks}/Media/tv", files=["S01E01.mkv"])
    show_tmdb.title = "Orbit Seven Part Two"
    here = f"{garage}/tv/Orbit Seven Part Two/S01E02.mkv"
    _season(plex, [[here]])
    plex.seasons[0]["episodes"][0]["number"] = 2
    _named(plex, 900, show_tmdb.title)

    _read(conn, plex)

    assert _filed(conn) == [
        (9, 1, f"{disks}/Media/tv/Orbit Seven/S01E01.mkv"),
        (9, 2, None),
        (900, 1, None),
        (900, 2, here),
    ]


def test_a_season_that_left_comes_back_with_a_file_plex_names_by_another_id(
    conn, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    series, _ = _tracked_show(conn, f"{garage}/tv")
    wanted._evict_season(conn, series, 1, NOW.isoformat(), None)
    conn.commit()
    here = f"{garage}/tv/Orbit Seven/S01E01.mkv"
    _season(plex, [[here]])
    _named(plex, 900)

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, here), (9, 2, None)]


def test_a_second_copy_is_one_though_plex_names_its_show_by_another_id(
    conn, disks, garage, plex, show_tmdb
):
    _was_mediamans(conn, garage)
    _in_use(conn, garage, plex)
    _, (slot, _) = _tracked_show(conn, f"{disks}/Media/tv", files=["S01E01.mkv"])
    here = f"{garage}/tv/Orbit Seven/S01E01.mkv"
    _season(plex, [[f"{disks}/Media/tv/Orbit Seven/S01E01.mkv"], [here]])
    _named(plex, 900)

    _read(conn, plex)

    assert _to_settle(conn) == [(slot, here)]


def test_a_tracked_show_keeps_its_download_when_plex_names_another_shows_folder_as_its(
    conn, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{garage}/tv", files=["S01E01.mkv"])
    other, slots = _tracked_show(conn, f"{garage}/tv", tmdb_id=900, title="Long Field", tvdb_id=71)
    grab = _downloading(conn, other, slots[1])
    before = dict(store.get_series(conn, other))
    first, second = (f"{garage}/tv/Orbit Seven/S01E0{n}.mkv" for n in (1, 2))
    _season(plex, [[first]], [[second]])
    _named(plex, 900, "Long Field", 71)

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, first), (9, 2, None), (900, 1, None), (900, 2, None)]
    assert dict(store.get_series(conn, other)) == before
    assert conn.execute("SELECT state FROM engine_grabs WHERE id = ?", (grab,)).fetchone()[0] == (
        "downloading"
    )
    assert [e["monitored"] for e in store.list_episodes(conn, other)] == [1, 1]


@pytest.mark.parametrize("numbers", [(1,), (2,)], ids=["the file on record", "one beside it"])
def test_a_folder_spelled_with_parted_accents_is_still_its_shows(
    conn, garage, plex, show_tmdb, numbers
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{garage}/tv", title="Café Sol", files=["S01E01.mkv"])
    before = _filed(conn)
    folder = unicodedata.normalize("NFD", f"{garage}/tv/Café Sol")
    _season(plex, *([[f"{folder}/S01E0{n}.mkv"]] for n in numbers))
    plex.seasons[0]["episodes"][0]["number"] = numbers[0]
    _named(plex, 900, "Orbit Seven", 71)

    _read(conn, plex)

    assert _filed(conn) == before


def test_a_film_file_spelled_with_parted_accents_is_on_record_once(conn, garage, plex):
    _was_mediamans(conn, garage)
    _in_use(conn, garage, plex)
    root = _root(conn, f"{garage}/films")
    film = store.add_movie(
        conn, tmdb_id=7, title="Café", now=NOW.isoformat(), root_folder_id=root, path="Café"
    )
    store.add_movie_file(conn, film, "Café.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    _film(plex, 700, [unicodedata.normalize("NFD", f"{garage}/films/Café/Café.mkv")])

    _read(conn, plex)

    assert [r[0] for r in conn.execute("SELECT tmdb_id FROM engine_movies")] == [7]


def test_a_file_on_record_is_no_second_copy_by_another_spelling(conn, disks, garage, plex):
    _was_mediamans(conn, garage)
    _in_use(conn, garage, plex)
    _, _, elsewhere = _on_record(conn, disks)
    other = store.add_movie(
        conn,
        tmdb_id=8,
        title="Long Field",
        now=NOW.isoformat(),
        root_folder_id=_root(conn, f"{garage}/films"),
        path="Old Harbour",
    )
    store.add_movie_file(conn, other, "Café.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    here = unicodedata.normalize("NFD", f"{garage}/films/Old Harbour/Café.mkv")
    _film(plex, 7, [elsewhere], [here])

    _read(conn, plex)

    assert _to_settle(conn) == []


def test_a_new_film_is_recorded_without_the_file_of_another(conn, garage, plex):
    _in_use(conn, garage, plex)
    theirs, own = (f"{garage}/films/{n}/Old Harbour.mkv" for n in ("Old Harbour", "Old Harbour 2"))
    film = store.add_movie(
        conn,
        tmdb_id=7,
        title="Old Harbour",
        now=NOW.isoformat(),
        root_folder_id=_root(conn, f"{garage}/films"),
        path="Old Harbour",
    )
    store.add_movie_file(conn, film, "Old Harbour.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    _film(plex, 700, [theirs], [own])

    _read(conn, plex)

    found = conn.execute(
        "SELECT m.tmdb_id, p.path FROM engine_file_places p JOIN engine_movies m"
        " ON m.id = p.title_id WHERE p.kind = 'movie' ORDER BY m.tmdb_id"
    )
    assert [tuple(row) for row in found] == [(7, theirs), (700, own)]


def test_a_film_plex_names_by_another_id_is_on_record_with_its_copy_on_the_added_disk(
    conn, disks, garage, plex
):
    _in_use(conn, garage, plex)
    _, _, elsewhere = _on_record(conn, disks)
    conn.execute("UPDATE engine_movies SET monitored = 0")
    conn.commit()
    here = f"{garage}/films/Old Harbour/Old Harbour.720p.WEB-DL.mkv"
    _film(plex, 700, [elsewhere], [here])

    _read(conn, plex)

    assert sorted(r[0] for r in conn.execute("SELECT path FROM engine_file_places")) == sorted(
        [elsewhere, here]
    )
    assert _sought(conn) == (0, 0)


def test_a_show_that_gets_the_folder_just_before_another_is_written_keeps_it(
    conn, garage, plex, show_tmdb, monkeypatch
):
    _in_use(conn, garage, plex)
    show_tmdb.title = "Long Field"
    planned = adopt_plex.plan_refresh

    def meanwhile(*args, **kwargs):
        _tracked_show(conn, f"{garage}/tv")
        return planned(*args, **kwargs)

    monkeypatch.setattr(adopt_plex, "plan_refresh", meanwhile)
    _season(plex, [[f"{garage}/tv/Orbit Seven/S01E01.mkv"]])
    _named(plex, 900, "Long Field", 71)

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, None), (9, 2, None)]


def test_a_title_left_out_at_a_disks_reading_is_logged_once_with_its_reason(
    conn, garage, plex, show_tmdb, caplog
):
    _in_use(conn, garage, plex)
    _film(plex, None, [f"{garage}/films/Home Video/Home Video.mkv"])
    _season(plex, [[f"{garage}/tv/Orbit Seven/S01E01.mkv"]])

    def unavailable():
        raise TmdbError("HTTP 503")

    show_tmdb.meanwhile = unavailable

    for minutes in (1, 2, 5):
        adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=minutes))

    told = [r.getMessage() for r in caplog.records if "disks.title_left_out" in r.getMessage()]
    assert len(told) == 1
    assert "Home Video" in told[0] and "Plex has no TMDB id for it" in told[0]


def test_a_show_is_not_recorded_in_the_folder_another_has_on_a_second_disk(
    conn, disks, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _, (slot, _) = _tracked_show(conn, f"{disks}/Media/tv")
    store.add_episode_file(
        conn,
        slot,
        "S01E01.mkv",
        NOW.isoformat(),
        size_bytes=4,
        root_folder_id=_root(conn, f"{garage}/tv"),
    )
    conn.commit()
    before = _filed(conn)
    show_tmdb.title = "Long Field"
    _season(plex, [[f"{garage}/tv/Orbit Seven/S01E02.mkv"]])
    plex.seasons[0]["episodes"][0]["number"] = 2
    _named(plex, 900, "Long Field", 71)

    _read(conn, plex)

    assert _filed(conn) == before


def test_a_new_show_plex_lists_under_two_ids_is_recorded_once_with_all_its_files(
    conn, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    files = [f"{garage}/tv/Orbit Seven/S01E0{n}.mkv" for n in (1, 2)]
    for number, (path, tmdb_id) in enumerate(zip(files, (9, 900), strict=True), 1):
        _season(plex, [[path]])
        plex.seasons[-1]["episodes"][0]["number"] = number
        _named(plex, tmdb_id)

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, files[0]), (9, 2, files[1])]


def test_a_tracked_show_still_wants_an_episode_plex_takes_from_another_librarys_show(
    conn, disks, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{disks}/Media/anime", files=["S01E01.mkv"])
    other, _ = _tracked_show(conn, f"{garage}/tv", tmdb_id=900, title="Long Field", tvdb_id=71)
    own, theirs = (
        f"{garage}/tv/Long Field/S01E01.mkv",
        f"{disks}/Media/anime/Orbit Seven/S01E02.mkv",
    )
    _season(plex, [[own]], [[theirs]])
    _named(plex, 900, "Long Field", 71)

    _read(conn, plex)

    assert _filed(conn)[2:] == [(900, 1, own), (900, 2, None)]
    assert store.list_episodes(conn, other)[1]["monitored"] == 1


def test_a_show_in_a_folder_of_its_own_inside_anothers_is_recorded(conn, garage, plex, show_tmdb):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{garage}/tv", files=["S01E01.mkv"])
    show_tmdb.title = "Long Field"
    here = f"{garage}/tv/Orbit Seven/Long Field/S01E01.mkv"
    _season(plex, [[here]])
    _named(plex, 900, "Long Field", 71)

    _read(conn, plex)

    assert (900, 1, here) in _filed(conn)


@pytest.mark.parametrize("home", ["Media", "Garage"])
def test_an_episode_is_filed_in_its_shows_folder_as_the_disk_spells_it(
    conn, disks, garage, plex, show_tmdb, home
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{disks}/{home}/tv", title="Café Sol", files=["S01E01.mkv"])
    _follows_from(conn, f"{disks}/{home}/tv")
    here = f"{garage}/tv/{unicodedata.normalize('NFD', 'Café Sol')}/S01E02.mkv"
    _season(plex, [[here]])
    plex.seasons[0]["episodes"][0]["number"] = 2
    _named(plex, 9, "Café Sol")

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, f"{disks}/{home}/tv/Café Sol/S01E01.mkv"), (9, 2, here)]


def test_a_second_copy_is_recorded_where_the_disk_spells_its_folder_with_parted_accents(
    conn, disks, garage, plex
):
    _was_mediamans(conn, garage)
    _in_use(conn, garage, plex)
    movie, _, _ = _on_record(conn, disks)
    conn.execute("UPDATE engine_movies SET path = 'Café'")
    conn.commit()
    parted_name = unicodedata.normalize("NFD", "Café")
    here = f"{garage}/films/{parted_name}/Old Harbour.mkv"
    _film(plex, 7, [f"{disks}/Media/films/{parted_name}/Old Harbour.mkv"], [here])

    _read(conn, plex)

    assert _to_settle(conn) == [(movie, here)]


def test_a_file_of_two_episodes_is_recorded_once_by_either_spelling(conn, garage, plex, show_tmdb):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{garage}/tv", files=["Café.mkv"])
    here = f"{garage}/tv/Orbit Seven/{unicodedata.normalize('NFD', 'Café.mkv')}"
    _season(plex, [[here]], [[here]])
    _named(plex, 9)

    _read(conn, plex)

    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1
    assert None not in [path for _, _, path in _filed(conn)]


def test_a_show_on_two_disks_is_not_recorded_twice_where_nothing_has_its_tvdb_id(
    conn, disks, garage, plex, show_tmdb
):
    _in_use(conn, garage, plex)
    _tracked_show(conn, f"{disks}/Media/tv", tvdb_id=None, files=["S01E01.mkv"])
    _follows_from(conn, f"{disks}/Media/tv")
    before = _filed(conn)
    first = f"{disks}/Media/tv/Orbit Seven/S01E01.mkv"
    _season(plex, [[first]], [[f"{garage}/tv/Orbit Seven/S01E02.mkv"]])
    _named(plex, 900, tvdb_id=None)

    _read(conn, plex)

    assert _filed(conn) == before


@pytest.mark.parametrize("more", [1, 2])
def test_a_tracked_show_keeps_its_download_when_its_files_lie_deeper_in_anothers_folder(
    conn, garage, plex, show_tmdb, more
):
    _in_use(conn, garage, plex)
    inside = "Orbit Seven Complete 1080p"
    _tracked_show(conn, f"{garage}/tv", files=[f"{inside}/S01E01.mkv"])
    other, slots = _tracked_show(
        conn, f"{garage}/tv", tmdb_id=900, tvdb_id=71, path="Orbit Seven (2024)"
    )
    aired = (NOW - timedelta(days=400)).isoformat()
    store.add_episode(conn, other, 1, 3, air_date_utc=aired)
    grab = _downloading(conn, other, slots[1])
    before = _filed(conn), dict(store.get_series(conn, other))
    folder = f"{garage}/tv/Orbit Seven/{inside}"
    _season(plex, *([[f"{folder}/S01E0{n}.mkv"]] for n in range(1, 2 + more)))
    _named(plex, 900, tvdb_id=71)

    _read(conn, plex)

    assert (_filed(conn), dict(store.get_series(conn, other))) == before
    assert conn.execute("SELECT state FROM engine_grabs WHERE id = ?", (grab,)).fetchone()[0] == (
        "downloading"
    )
    assert [e["monitored"] for e in store.list_episodes(conn, other)] == [1, 1, 1]


def test_a_show_that_left_and_is_known_by_tmdbs_name_alone_is_logged(
    conn, garage, plex, show_tmdb, caplog
):
    _in_use(conn, garage, plex)
    series, _ = _tracked_show(conn, f"{garage}/tv")
    wanted._evict_season(conn, series, 1, NOW.isoformat(), None)
    conn.commit()
    _season(plex, [[f"{garage}/tv/Orbit Seven/S01E01.mkv"]])
    _named(plex, 900, "Orbit VII")

    _read(conn, plex)

    assert _filed(conn) == [(9, 1, None), (9, 2, None)]
    told = [r.getMessage() for r in caplog.records if "disks.title_left_out" in r.getMessage()]
    assert len(told) == 1
    assert "Orbit VII" in told[0] and "left the library" in told[0]
