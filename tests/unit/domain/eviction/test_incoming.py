"""The bytes about to land on each library disk, from the download engine's downloads."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.api import Landing, TitleKey
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.incoming import foresee_engine

GB = 10**9
MOVIES = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, 900 * GB, True)


def _landing(ref="a", folder="/movies/Film", bytes_=10 * GB, title="Film"):
    return Landing(ref, TitleKey("movie", 1), title, folder, bytes_)


def _foresee(*landings, disks=(MOVIES,)):
    return foresee_engine({"/movies": landings}, disks, {x.ref: x.bytes for x in landings})


def _bytes_on(report, key="/media/movies"):
    return sum(landing.bytes for landing in report.by_disk.get(key, ()))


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
    left = {"new": 10 * GB, "begun": 3 * GB, "written": 0, "lost": None}

    report = foresee_engine({"/movies": landings}, [MOVIES], left)

    asked = [(x.title, x.bytes) for x in report.by_disk["/media/movies"]]
    assert asked == [("begun", 3 * GB), ("new", 10 * GB)]
    assert [c.title for c in report.cannot_tell] == ["lost"]
