"""The bytes about to land on each library disk, from the download engine's downloads."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.api import Landing, TitleKey
from mediaman.domain.eviction import incoming
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.incoming import foresee_engine

GB = 10**9
MOVIES = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, 900 * GB, True)


@pytest.fixture(autouse=True)
def _forget_room_made():
    incoming.forget_room_made()
    yield
    incoming.forget_room_made()


def _landing(ref="a", folder="/movies/Film", bytes_=10 * GB, title="Film"):
    return Landing(ref, TitleKey("movie", 1), title, folder, bytes_)


def _foresee(*landings, disks=(MOVIES,)):
    return foresee_engine({"/movies": landings}, disks)


def _bytes_on(report, key="/media/movies"):
    found = report.by_disk.get(key)
    return found.bytes if found else 0


def test_a_folder_under_a_library_folders_own_path_is_on_its_disk():
    same = LibraryDisk("/data/movies", ("1",), ("/data/movies",), 8000 * GB, 0, True)

    report = _foresee(_landing(folder="/data/movies/Film"), disks=[same])

    assert _bytes_on(report, "/data/movies") == 10 * GB


def test_a_library_folder_named_like_the_engines_root_tells_alike_disks_apart():
    twin = LibraryDisk("/media/twin", ("2",), ("/media/twin",), 8000 * GB, 900 * GB, True)

    report = _foresee(_landing(), disks=[MOVIES, twin])

    assert _bytes_on(report) == 10 * GB
    assert report.cannot_tell == ()


@pytest.mark.parametrize(
    ("folder", "disks", "reason"),
    [
        ("/elsewhere/Film", [MOVIES], "no library disk"),
        (
            "/movies/Film",
            [LibraryDisk("/media/movies", ("1",), ("/media/movies",), 1, 1, False, "empty")],
            "cannot read",
        ),
        (
            "/movies/Film",
            [LibraryDisk("/media/movies", ("1",), ("/media/movies",), 1, 1, True, pooled=True)],
            "pool",
        ),
    ],
    ids=["no_disk", "untrusted", "pooled"],
)
def test_a_download_whose_disk_cannot_be_told_costs_nothing_and_is_reported(folder, disks, reason):
    report = _foresee(_landing(folder=folder), disks=disks)

    assert report.by_disk == {}
    assert [c.title for c in report.cannot_tell] == ["Film"]
    assert reason in report.cannot_tell[0].reason


def _passes(free_each_pass, *, room_made_after_first=True):
    """The bytes each pass asks for one 61 GB download, the disk reading the free bytes given
    at each pass."""
    asked = []
    for free in free_each_pass:
        disk = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, free, True)
        report = _foresee(_landing(bytes_=61 * GB), disks=[disk])
        asked.append(_bytes_on(report))
        found = report.by_disk.get("/media/movies")
        if found and room_made_after_first:
            incoming.room_made_for("/media/movies", free, found.landings)
    return asked


def test_a_download_room_was_made_for_is_not_asked_for_again_while_it_is_copied_in():
    # Room made at 61 GB free; the import then copies 20 GB, then 41 GB, in.
    assert _passes([61 * GB, 41 * GB, 20 * GB]) == [61 * GB, 0, 0]


def test_a_download_room_was_never_made_for_keeps_asking():
    assert _passes([10 * GB, 10 * GB], room_made_after_first=False) == [61 * GB, 61 * GB]


def test_a_download_that_leaves_the_queue_and_comes_back_is_asked_for_again():
    landing = _foresee(_landing())
    incoming.room_made_for("/media/movies", 900 * GB, landing.by_disk["/media/movies"].landings)
    _foresee()

    assert _bytes_on(_foresee(_landing())) == 10 * GB


def test_bytes_room_was_made_for_stay_reserved_until_the_download_has_written_them():
    a, b = _landing("a", bytes_=41 * GB, title="A"), _landing("b", bytes_=41 * GB, title="B")

    def passed(free, *landings):
        disk = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, free, True)
        return _foresee(*landings, disks=[disk]).by_disk["/media/movies"]

    incoming.room_made_for("/media/movies", 61 * GB, passed(61 * GB, a).landings)

    # Nothing of A is written yet, so B's room must leave A's 41 GB alone.
    assert passed(61 * GB, a, b).reserved == 41 * GB
    # 21 GB of A is copied in: only what is left of it stays reserved, not counted twice.
    assert passed(40 * GB, a, b).reserved == 20 * GB


@pytest.mark.parametrize("how", ["asked for again", "gone from the queue"])
def test_a_download_that_gives_up_its_room_takes_its_bytes_out_of_the_reserve(how):
    a, b = _landing("a", bytes_=40 * GB, title="A"), _landing("b", bytes_=20 * GB, title="B")
    c = _landing("c", bytes_=GB, title="C")

    def passed(free, *landings):
        disk = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, free, True)
        return _foresee(*landings, disks=[disk]).by_disk["/media/movies"]

    incoming.room_made_for("/media/movies", 80 * GB, passed(80 * GB, a, b).landings)

    # 35 GB of A has been copied in since, so 5 GB of it is still to write.
    if how == "asked for again":
        incoming.ask_again(["b"])
        report = passed(45 * GB, a, b)
    else:
        report = passed(45 * GB, a, c)

    assert report.reserved == 5 * GB
