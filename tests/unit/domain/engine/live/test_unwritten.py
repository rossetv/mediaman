"""What a running download has still to write on its library's disk, read from real files."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.run import DISK_AWAY
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.live.unwritten import ClientFolders, still_to_write
from tests.helpers.mountinfo import container_mounts

NOW = "2026-03-01T12:00:00+00:00"
K = 64 * 1024
NAME = "Glass.Harbour.2020.1080p-GRP"


class _Film:
    """One download of 10 K, and the two folders the client may finish it in."""

    def __init__(self, conn, base: Path) -> None:
        self.conn = conn
        self.library = base / "media"
        self.inside = self.library / ".mediaman-incoming" / "mm-movies"
        self.outside = base / "fast" / "mm-movies"
        self.library.mkdir()
        root = store.add_root_folder(conn, "movie", str(self.library), NOW)
        film = store.add_movie(conn, tmdb_id=1, title="Glass Harbour", now=NOW)
        store.set_title_path(conn, "movie", film, root, "Glass Harbour")
        self.grab = state.begin_grab(
            conn, tracking_id="ref", kind="movie", title_id=film, movie_id=film,
            release_title=NAME, origin="press", now=NOW, size_bytes=10 * K,
        )  # fmt: skip
        self.target = self.library / "Glass Harbour" / "film.mkv"
        self.dest = self.inside

    def left(self, where: str, error: str | None = None, *, listed: bool = True) -> int | None:
        uses = self.uses(where, error, listed=listed)
        return uses and uses[0].left

    def uses(self, where: str, error: str | None, *, listed: bool = True):
        self.conn.execute("UPDATE engine_grabs SET state = ?, last_error = ?", (where, error))
        job = DownloadJob(
            "1", "ref", NAME, JobStatus.DOWNLOADING, "mm-movies", 10 * K, 10 * K, False
        )
        found = still_to_write(
            self.conn,
            {"ref": job} if listed else {},
            lambda: ClientFolders([ClientCategory("mm-movies", str(self.dest))], "", {}),
            PathMapper([]),
        )
        return found["ref"]

    def step(self, *, aside: Path | None = None, step: str = "transferring") -> None:
        self.conn.execute(
            "INSERT INTO engine_import_steps (grab_id, source_path, target_path, temp_path, step,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (self.grab, str(self.dest / NAME / "film.mkv"), str(self.target),
             str(aside) if aside else None, step, NOW),
        )  # fmt: skip


def _write(path: Path, units: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * (units * K))


@pytest.fixture
def film(conn, tmp_path, monkeypatch):
    base = container_mounts(
        monkeypatch,
        tmp_path,
        "31 20 0:52 /media {base}/media rw - ext4 /dev/one rw",
        "32 20 0:52 /fast {base}/fast rw - ext4 /dev/one rw",
    )
    return _Film(conn, Path(base))


def test_inside_the_library_what_the_client_wrote_is_taken_off_even_while_it_unpacks(film):
    assert film.left("downloading") == 10 * K  # its folder is not made yet
    _write(film.inside / NAME / "extras" / "a.mkv", 2)
    _write(film.inside / NAME / "_unpack" / "film.mkv", 5)

    assert film.left("downloading") == 3 * K
    assert film.left("completed", listed=False) == 0


def test_the_way_into_a_category_the_client_writes_in_capitals_is_known(film):
    """Without it better copies are never taken."""
    film.inside.mkdir(parents=True)
    there = ClientFolders([ClientCategory("MM-Movies", str(film.inside))], "", {})
    root = str(film.library)
    assert unwritten.way_in(film.conn, there, PathMapper([]), root, "mm-movies")


def test_a_file_the_client_has_only_set_aside_room_for_is_not_taken_for_written(film):
    (film.inside / NAME).mkdir(parents=True)
    with open(film.inside / NAME / "film.mkv", "wb") as out:
        out.truncate(10 * K)

    assert film.left("downloading") == 10 * K


def test_on_another_mount_the_whole_download_is_still_to_be_copied(film):
    film.dest = film.outside
    _write(film.outside / NAME / "film.mkv", 8)

    assert film.left("downloading") == 10 * K
    assert film.left("completed", listed=False) == 8 * K


def test_a_planned_copy_needs_its_file_less_the_part_copied_until_it_is_at_its_place(film):
    film.dest = film.outside
    _write(film.outside / NAME / "film.mkv", 8)
    film.step()
    assert film.left("importing") == 8 * K
    _write(film.target.parent / ".mediaman-part-abcd1234", 3)
    assert film.left("importing") == 5 * K
    os.rename(film.target.parent / ".mediaman-part-abcd1234", film.target)
    _write(film.target, 8)
    assert film.left("importing") == 0


def test_an_old_file_of_the_same_size_at_the_place_is_not_taken_for_the_new_one(film):
    film.dest = film.outside
    _write(film.outside / NAME / "film.mkv", 8)
    _write(film.target, 8)
    aside = film.target.parent / "aside"
    film.step(aside=aside)

    assert film.left("importing") == 8 * K
    os.rename(film.target, aside)
    _write(film.target, 8)
    assert film.left("importing") == 0


def test_a_replaced_file_that_waits_to_be_deleted_is_counted_as_on_its_way_out(film):
    old = store.add_movie_file(film.conn, 1, "old.mkv", NOW)
    _write(film.target.parent / "old.mkv", 5)
    _write(film.target, 8)
    film.step(step="done")
    film.conn.commit()
    store.record_movie_file(
        film.conn, 1, "film.mkv", NOW, old=[old], imported_from_grab_id=film.grab
    )

    [use] = film.uses("importing", None)

    assert [(Path(f.path).name, f.bytes) for f in use.replaces] == [("old.mkv", 5 * K)]


def test_an_old_file_of_two_episodes_is_counted_once_until_it_is_deleted(conn, tmp_path):
    root = store.add_root_folder(conn, "tv", str(tmp_path), NOW)
    show = store.add_series(
        conn, tmdb_id=1, title="Show", now=NOW, root_folder_id=root, path="Show"
    )
    eps = [store.add_episode(conn, show, 1, n) for n in (1, 2)]
    both = store.add_episode_file(conn, eps, "both.mkv", NOW)
    grab = state.begin_grab(
        conn, tracking_id="ref", kind="tv", title_id=show, episode_ids=eps,
        release_title=NAME, origin="press", now=NOW, size_bytes=10 * K,
    )  # fmt: skip
    found = []
    for ep in eps:
        store.record_episode_file(
            conn, [ep], f"{ep}.mkv", NOW, old=[both], imported_from_grab_id=grab
        )
        found.append(unwritten._old_files(conn)[grab])

    # First as the file the second still has, then as one that waits.
    assert found == [[(f"{tmp_path}/Show/both.mkv", False)]] * 2


def test_an_import_on_one_mount_moves_its_file_and_writes_nothing(film):
    _write(film.inside / NAME / "film.mkv", 8)
    film.step(step="planned")

    assert film.left("importing") == 0


def test_a_held_download_claims_what_the_client_left_of_it_to_copy(film):
    film.inside.mkdir(parents=True)
    assert not film.left("held", "warned", listed=False)
    _write(film.inside / NAME / "film.mkv", 9)
    assert film.left("held", "warned", listed=False) == 0

    film.dest = film.outside
    _write(film.outside / NAME / "film.mkv", 7)
    assert film.left("held", "warned", listed=False) == 7 * K


@pytest.mark.parametrize("fault", ["no folder in sight", "not listed", "unreadable"])
def test_what_is_left_is_not_guessed_when_the_files_cannot_be_seen(film, fault):
    film.inside.mkdir(parents=True)
    if fault == "no folder in sight":
        film.dest = Path("/nowhere/mm-movies")
    elif fault == "unreadable":
        (film.inside / NAME).write_bytes(b"not a folder")

    assert film.left("downloading", listed=fault != "not listed") is None


def test_a_download_that_moves_on_while_it_is_looked_at_is_left_out(film):
    film.conn.execute("UPDATE engine_grabs SET state = 'downloading'")

    def folders():
        film.conn.execute("UPDATE engine_grabs SET state = 'importing'")
        return ClientFolders([ClientCategory("mm-movies", str(film.inside))], "", {})

    assert still_to_write(film.conn, {}, folders, PathMapper([])) == {}


@pytest.mark.parametrize("why", [DISK_AWAY, "the root folder /media is not mounted"])
def test_a_download_held_for_a_disk_goes_on_by_itself(film, why):
    film.dest = film.outside
    _write(film.outside / NAME / "film.mkv", 8)

    def leaving(error):
        return sum(use.leaving for use in film.uses("held", error, listed=False))

    assert leaving("warned") == 0 < leaving(why)


@pytest.mark.parametrize(
    ("fault", "room"),
    [(FileNotFoundError, None), (PermissionError, None), (OSError, 0)],
    ids=["not shared with mediaman", "not to be read", "a disk that fails"],
)
def test_a_folder_of_the_clients_that_is_not_seen_holds_back_no_download_but_a_failing_disk_does(
    monkeypatch, fault, room
):
    def stat(path, *args, **kwargs):
        raise fault(5, "no word on it")

    monkeypatch.setattr(unwritten.os, "stat", stat)
    client = SimpleNamespace(
        categories=lambda: [], inter_dir=lambda: "/downloads/inter", inter_disk=lambda: None
    )
    unwritten._inter_reads.reset()
    try:
        folders = unwritten.read_client(client, PathMapper([]), [])
        assert unwritten.temp_room(folders, {}) == room
    finally:
        unwritten._inter_reads.reset()


def _on_another_disk(film, name: str) -> Path:
    """The film's library folder on a second disk, made."""
    folder = film.library.parent / name
    folder.mkdir()
    store.add_root_folder(film.conn, "movie", str(folder), NOW)
    return folder


def _root_id(conn, path: Path) -> int:
    return conn.execute(
        "SELECT id FROM engine_root_folders WHERE path = ?", (str(path),)
    ).fetchone()[0]


def test_a_download_that_lands_on_another_disk_is_counted_there(film):
    other = _on_another_disk(film, "garage")
    film.conn.execute("UPDATE engine_grabs SET root_folder_id = ?", (_root_id(film.conn, other),))
    film.dest = other / ".mediaman-incoming" / "mm-movies"

    assert [u.folder for u in film.uses("downloading", None)] == [str(other)]


@pytest.mark.parametrize("away", [False, True])
def test_an_old_file_on_another_disk_is_told_where_it_is(film, monkeypatch, away):
    other = _on_another_disk(film, "garage")
    old = other / "Glass Harbour" / "old.mkv"
    _write(old, 4)
    movie = film.conn.execute("SELECT id FROM engine_movies").fetchone()[0]
    store.add_movie_file(film.conn, movie, "old.mkv", NOW)
    film.conn.execute(
        "UPDATE engine_movie_files SET root_folder_id = ?", (_root_id(film.conn, other),)
    )
    if away:
        monkeypatch.setattr(unwritten.presence, "away", lambda conn: [str(other)])

    found = film.uses("downloading", None)[0].replaces

    # A disk that is away is not asked.
    assert [f.path for f in found] == ([] if away else [str(old)])


def test_folders_of_one_disk_are_listed_once_however_free_space_reads(conn, tmp_path, monkeypatch):
    folders = [tmp_path / "films", tmp_path / "tv"]
    for folder in folders:
        folder.mkdir()
        (folder / "something").write_text("x")
        store.add_root_folder(conn, "movie", str(folder), NOW)
    made = conn.execute(
        "INSERT INTO engine_disks (name, path, added_at) VALUES ('Media', ?, ?)",
        (str(tmp_path), NOW),
    )
    conn.execute("UPDATE engine_root_folders SET disk_id = ?", (made.lastrowid,))
    free = iter(range(0, 10**15, 10**12))
    # Something is being written meanwhile.
    monkeypatch.setattr(unwritten, "_usage", lambda folder: (10**15, next(free)))

    assert set(unwritten.library_disks(conn).values()) == {str(folders[0])}
