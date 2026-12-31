"""Setting up a disk: what is offered, and the folders, Plex and NZBGet it is told of."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.disks import adding, measuring, plex_folders
from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.nzbget_setup import SetupNotDone, disk_categories
from mediaman.domain.engine.library import places, store
from mediaman.platform.storage import mounts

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
        self.busy = False

    def scanning(self, library):
        return self.busy

    def get_movie_items(self, library):
        return self.movies

    def get_show_seasons(self, library, *, specials=False):
        return []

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


def _film(conn, plex, path, tmdb_id, *, lists):
    """Put a film's file at *path* and have Plex list it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(b"film")
    title = os.path.basename(os.path.dirname(path))
    plex.movies.append(
        {
            "title": title,
            "tmdb_id": tmdb_id,
            "year": 2019,
            "added_at": NOW,
            "tracked_files": [{"path": file_path, "size": 4} for file_path in (*lists, path)],
        }
    )


def test_films_a_disk_has_already_are_recorded_once_plex_has_read_it(conn, garage, plex):
    disk_id = adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    _film(conn, plex, f"{garage}/films/Old Harbour/Old Harbour.mkv", 7, lists=())
    _film(conn, plex, f"{garage}/films/Home Video/Home Video.mkv", None, lists=())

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


def test_a_second_copy_on_an_added_disk_is_kept_beside_the_one_on_record(conn, disks, garage, plex):
    adding.begin(conn, garage, "Garage")
    adding.carry_on(conn, plex, None, now=NOW)
    elsewhere = f"{disks}/Media/films/Old Harbour/Old Harbour.mkv"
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
    current = store.add_movie_file(conn, movie, "Old Harbour.mkv", NOW.isoformat(), size_bytes=4)
    conn.commit()
    _film(conn, plex, f"{garage}/films/Old Harbour/Old Harbour.mkv", 7, lists=[elsewhere])

    adding.carry_on(conn, plex, None, now=NOW + timedelta(minutes=1))

    assert conn.execute("SELECT file_id FROM engine_movies").fetchone()[0] == current
    parted = conn.execute(
        "SELECT p.slot_id, f.path FROM engine_parted_files p"
        " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
    ).fetchall()
    assert [tuple(r) for r in parted] == [(movie, f"{garage}/films/Old Harbour/Old Harbour.mkv")]
