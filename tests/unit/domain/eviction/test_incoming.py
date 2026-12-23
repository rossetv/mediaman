"""The bytes about to land on each library disk, from the download engine's downloads."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.api import DiskUse, Landing, TitleKey
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.incoming import Incoming, foresee_engine

GB = 10**9
MOVIES = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, 900 * GB, True)


def _landing(ref="a", folder="/movies/Film", bytes_=10 * GB, title="Film"):
    return Landing(ref, TitleKey("movie", 1), title, folder, bytes_)


def _foresee(*landings, disks=(MOVIES,)):
    return foresee_engine({"/movies": landings}, disks, {x.ref: _uses(x.bytes) for x in landings})


def _uses(left, leaving=0, folder="/movies", **fields):
    return (DiskUse(folder, left, leaving, left, **fields),)


def _bytes_on(report, key="/media/movies"):
    return sum(landing.bytes for landing in report.by_disk.get(key, Incoming()).landings)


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


def test_only_what_is_left_of_each_download_is_asked_for_and_one_begun_goes_first():
    landings = [_landing(ref, title=ref) for ref in ("new", "begun", "written", "gone", "lost")]
    uses = {
        "new": _uses(10 * GB),
        "begun": _uses(3 * GB, leaving=4 * GB),
        "written": _uses(0),
        "lost": None,
    }

    report = foresee_engine({"/movies": landings}, [MOVIES], uses)

    asked = [(x.title, x.bytes) for x in report.by_disk["/media/movies"].landings]
    assert asked == [("begun", 3 * GB), ("new", 10 * GB)]
    assert report.by_disk["/media/movies"].leaving == 4 * GB
    assert [c.title for c in report.cannot_tell] == ["lost"]


def test_a_download_passing_through_another_librarys_disk_counts_there_too():
    shows = LibraryDisk("/media/tv", ("2",), ("/media/tv",), 8000 * GB, 900 * GB, True)
    uses = {"a": (*_uses(10 * GB), *_uses(4 * GB, 6 * GB, "/tv", passing=True))}

    report = foresee_engine({"/movies": [_landing()]}, [MOVIES, shows], uses)

    [there] = report.by_disk["/media/tv"].landings
    assert (there.bytes, there.passing, report.by_disk["/media/tv"].leaving) == (
        4 * GB, True, 6 * GB,
    )  # fmt: skip
    assert not report.by_disk["/media/movies"].landings[0].passing


def test_what_a_silent_client_has_on_a_disk_counts_though_the_disk_goes_by_another_folder_now():
    disk = LibraryDisk(
        "/media/anime", ("1", "2"), ("/media/anime", "/media/movies"), 8000 * GB, 900 * GB, True
    )
    known = {"a": {"/media/movies": (4 * GB, 0)}}

    report = foresee_engine({"/movies": [_landing()]}, [disk], {"a": None}, (), known)

    assert report.by_disk["/media/anime"].leaving == 4 * GB


@pytest.mark.parametrize(("long_away", "leaves"), [(False, 6 * GB), (True, 0)])
def test_a_download_whose_librarys_disk_is_away_asks_for_no_room_and_leaves_until_that_is_long(
    long_away, leaves
):
    away = LibraryDisk(
        "/media/movies", ("1",), ("/media/movies",), 0, 0, False, "empty", long_away=long_away
    )
    shows = LibraryDisk("/media/tv", ("2",), ("/media/tv",), 8000 * GB, 900 * GB, True)
    passes = {"a": (*_uses(10 * GB), *_uses(4 * GB, 6 * GB, "/tv", passing=True))}
    held = {"a": {"/media/tv": (6 * GB, 0)}}

    for uses in (passes, {"a": None}):
        report = foresee_engine({"/movies": [_landing()]}, [away, shows], uses, known=held)

        there = report.by_disk.get("/media/tv", Incoming())
        assert (there.landings, there.leaving) == ((), leaves)
        assert [c.title for c in report.cannot_tell] == ["Film"]


def test_a_download_of_an_away_disk_never_measured_is_no_silence_of_the_client_and_is_kept_whole():
    away = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 0, 0, False, "empty")
    shows = LibraryDisk("/media/tv", ("2",), ("/media/tv",), 8000 * GB, 900 * GB, True)

    report = foresee_engine({"/movies": [_landing()]}, [away, shows], {"a": None}, (), {})

    there = report.by_disk["/media/tv"]
    assert (there.leaving, there.unsure) == (10 * GB, 0)
    # Were it stopped now, what it has would still be waited for.
    assert report.there() == {"a": {"/media/tv": (10 * GB, 0)}}
