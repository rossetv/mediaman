"""The bytes about to land on each library disk, on each layout of downloads and libraries."""

from __future__ import annotations

import pytest
import requests

from mediaman.services.eviction import incoming
from mediaman.services.eviction.disks import LibraryDisk
from mediaman.services.eviction.incoming import ArrView, foresee, incoming_by_disk

GB = 10**9
LIBRARY = {"path": "/movies", "totalSpace": 8000 * GB, "freeSpace": 900 * GB}
DOWNLOADS = {"path": "/downloads", "totalSpace": 1000 * GB, "freeSpace": 400 * GB}
LIBRARY_DISK = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, 900 * GB, True)


@pytest.fixture(autouse=True)
def _forget_room_made():
    incoming.forget_room_made()
    yield
    incoming.forget_room_made()


def _row(title="Film", *, size=10 * GB, left=0, state="downloading", download="d1", path=None):
    return {
        "title": f"{title}.release",
        "movie": {"title": title, "path": path or f"/movies/{title}"},
        "size": size,
        "sizeleft": left,
        "trackedDownloadState": state,
        "status": "downloading",
        "downloadId": download,
    }


def _imported_from(*folders, client=None):
    return [
        {"data": {"droppedPath": f"{folder}/x.mkv", "downloadClientName": client}}
        for folder in folders
    ]


def _bytes_on(report, key="/media/movies"):
    found = report.by_disk.get(key)
    return found.bytes if found else 0


# ── Downloads on a disk of their own ──


def test_own_download_disk_needs_nothing_while_downloading():
    view = ArrView(
        "Radarr", [_row(left=4 * GB)], [LIBRARY, DOWNLOADS], _imported_from("/downloads")
    )
    report = foresee([view], [LIBRARY_DISK])
    assert _bytes_on(report) == 0
    assert report.cannot_tell == ()


def test_own_download_disk_needs_the_whole_size_once_complete_and_waiting_to_import():
    rows = [
        _row("Done", left=0, download="a"),
        _row("Blocked", left=0, state="importBlocked", download="b"),
    ]
    view = ArrView("Radarr", rows, [LIBRARY, DOWNLOADS], _imported_from("/downloads"))
    report = foresee([view], [LIBRARY_DISK])
    assert _bytes_on(report) == 20 * GB
    assert {landing.title for landing in report.by_disk["/media/movies"].landings} == {
        "Done",
        "Blocked",
    }


def test_an_imported_download_needs_no_room_again():
    view = ArrView("Radarr", [_row(state="imported")], [LIBRARY, DOWNLOADS], [])
    assert foresee([view], [LIBRARY_DISK]).by_disk == {}


# ── Downloads on the library's disk ──


def test_shared_disk_needs_what_is_left_plus_room_to_unpack_once_moving():
    # Two mounts of one disk, as a container's binds show it.
    downloads = {**DOWNLOADS, "totalSpace": 8000 * GB, "freeSpace": 900 * GB}
    view = ArrView(
        "Radarr", [_row(left=3 * GB)], [LIBRARY, downloads], _imported_from("/downloads")
    )
    assert _bytes_on(foresee([view], [LIBRARY_DISK])) == 13 * GB


def test_a_download_only_queued_needs_nothing_on_any_layout():
    view = ArrView("Radarr", [_row(left=10 * GB)], [LIBRARY], _imported_from("/movies/import"))
    report = foresee([view], [LIBRARY_DISK])
    assert report.by_disk == {} and report.cannot_tell == ()


def test_a_season_pack_is_counted_once():
    rows = [
        {**_row(left=0, download="pack"), "movie": None, "series": {"title": "Show", "path": p}}
        for p in ("/movies/Show",) * 3
    ]
    report = foresee([ArrView("Sonarr", rows, [LIBRARY], [])], [LIBRARY_DISK])
    assert _bytes_on(report) == 10 * GB


def _season_row(show, season):
    return {
        **_row(show),
        "movie": None,
        "series": {"title": show, "path": f"/movies/{show}"},
        "episode": {"seasonNumber": season},
    }


def test_a_seasons_download_is_named_with_its_show_and_a_films_by_its_title():
    rows = [_season_row("Dockside", 2), _season_row("Pilot Light", 0), _row("Harbour Lights")]
    rows[1]["downloadId"], rows[2]["downloadId"] = "d2", "d3"
    for row, path in zip(rows, ("/movies/a", "/movies/b", "/movies/c"), strict=True):
        (row.get("series") or row["movie"])["path"] = path
    report = foresee([ArrView("Sonarr", rows, [LIBRARY], [])], [LIBRARY_DISK])
    named = {landing.title for landing in report.by_disk["/media/movies"].landings}
    assert named == {"Dockside \u00b7 Season 2", "Pilot Light \u00b7 Specials", "Harbour Lights"}


# ── Several library disks ──


def test_downloads_share_one_library_disk_and_are_copied_to_the_other():
    tv_space = {"path": "/tv", "totalSpace": 6000 * GB, "freeSpace": 500 * GB}
    tv_disk = LibraryDisk("/media/tv", ("2",), ("/media/tv",), 6000 * GB, 500 * GB, True)
    rows = [
        _row("Film", left=2 * GB, download="a"),
        _row("Moving show", left=2 * GB, download="b", path="/tv/Moving"),
        _row("Done show", left=0, download="c", path="/tv/Done"),
    ]
    view = ArrView("Radarr", rows, [LIBRARY, tv_space], _imported_from("/movies/downloads"))
    report = foresee([view], [LIBRARY_DISK, tv_disk])
    assert _bytes_on(report) == 12 * GB
    assert _bytes_on(report, "/media/tv") == 10 * GB


def test_the_download_clients_own_imports_settle_where_it_downloads():
    rows = [{**_row(left=2 * GB), "downloadClient": "usenet"}]
    imports = _imported_from("/downloads", client="usenet") + _imported_from(
        "/movies/torrents", client="torrents"
    )
    view = ArrView("Radarr", rows, [LIBRARY, DOWNLOADS], imports)
    report = foresee([view], [LIBRARY_DISK])
    assert _bytes_on(report) == 0 and report.cannot_tell == ()


# ── What cannot be told ──


def test_with_no_import_yet_a_moving_download_cannot_be_told_but_a_complete_one_lands():
    rows = [_row("Moving", left=2 * GB, download="a"), _row("Done", left=0, download="b")]
    report = foresee([ArrView("Radarr", rows, [LIBRARY, DOWNLOADS], [])], [LIBRARY_DISK])
    assert [c.title for c in report.cannot_tell] == ["Moving"]
    assert _bytes_on(report) == 10 * GB


def test_imports_from_more_than_one_disk_cannot_be_told():
    view = ArrView(
        "Radarr",
        [_row(left=2 * GB)],
        [LIBRARY, DOWNLOADS],
        _imported_from("/downloads", "/movies/downloads"),
    )
    report = foresee([view], [LIBRARY_DISK])
    assert report.by_disk == {} and [c.title for c in report.cannot_tell] == ["Film"]


def test_two_disks_that_look_alike_cannot_be_told_apart():
    films = {**LIBRARY, "path": "/films"}
    a = LibraryDisk("/media/a", ("1",), ("/media/a",), 8000 * GB, 900 * GB, True)
    b = LibraryDisk("/media/b", ("2",), ("/media/b",), 8000 * GB, 900 * GB, True)
    report = foresee([ArrView("Radarr", [_row(path="/films/Film")], [films], [])], [a, b])
    assert report.by_disk == {} and [c.title for c in report.cannot_tell] == ["Film"]


def test_a_library_folder_named_like_the_services_root_tells_alike_disks_apart():
    twin = LibraryDisk("/media/twin", ("2",), ("/media/twin",), 8000 * GB, 900 * GB, True)
    report = foresee([ArrView("Radarr", [_row()], [LIBRARY], [])], [LIBRARY_DISK, twin])
    assert _bytes_on(report) == 10 * GB and report.cannot_tell == ()


def test_a_library_folder_at_the_services_own_path_is_its_disk():
    same = LibraryDisk("/data/media/movies", ("1",), ("/data/media/movies",), 8000 * GB, 0, True)
    space = {**LIBRARY, "path": "/data"}
    row = _row(path="/data/media/movies/Film")
    report = foresee([ArrView("Radarr", [row], [space], [])], [same])
    assert _bytes_on(report, "/data/media/movies") == 10 * GB


def test_a_disk_read_while_a_fast_download_moves_is_still_matched():
    # Read a few seconds apart, over a GB has gone; the totals still agree.
    films = {**LIBRARY, "path": "/films", "freeSpace": 898 * GB}
    disk = LibraryDisk("/media/a", ("1",), ("/media/a",), 8000 * GB, 900 * GB, True)
    report = foresee([ArrView("Radarr", [_row(path="/films/Film")], [films], [])], [disk])
    assert _bytes_on(report, "/media/a") == 10 * GB and report.cannot_tell == ()


def test_a_download_for_a_pooled_disk_cannot_be_told():
    pooled = LibraryDisk(
        "/media/movies", ("1",), ("/media/movies",), 8000 * GB, 900 * GB, True, pooled=True
    )
    report = foresee([ArrView("Radarr", [_row()], [LIBRARY], [])], [pooled])
    assert report.by_disk == {}
    assert [c.title for c in report.cannot_tell] == ["Film"]
    assert "pool" in report.cannot_tell[0].reason


# ── While a download lands ──


def _passes(free_each_pass, *, room_made_after_first=True):
    """The bytes each pass asks for one complete 61 GB download, the disk reading the free
    bytes given at each pass."""
    asked = []
    for free in free_each_pass:
        disk = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, free, True)
        library = {**LIBRARY, "freeSpace": free}
        view = ArrView("Radarr", [_row(size=61 * GB, state="importing")], [library, DOWNLOADS], [])
        report = foresee([view], [disk])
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
    disks = [LIBRARY_DISK]
    landing = foresee([ArrView("Radarr", [_row()], [LIBRARY], [])], disks)
    incoming.room_made_for("/media/movies", 900 * GB, landing.by_disk["/media/movies"].landings)
    foresee([ArrView("Radarr", [], [LIBRARY], [])], disks)
    assert _bytes_on(foresee([ArrView("Radarr", [_row()], [LIBRARY], [])], disks)) == 10 * GB


def _two_downloads(free, *rows):
    disk = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 8000 * GB, free, True)
    view = ArrView("Radarr", list(rows), [{**LIBRARY, "freeSpace": free}, DOWNLOADS], [])
    return foresee([view], [disk])


def test_bytes_room_was_made_for_stay_reserved_until_the_download_has_written_them():
    a, b = (
        _row("A", size=41 * GB, state="importPending", download="a"),
        _row("B", size=41 * GB, state="importPending", download="b"),
    )
    incoming.room_made_for("/media/movies", 61 * GB, foresee_landings(a))

    # Nothing of A is written yet, so B's room must leave A's 41 GB alone.
    report = _two_downloads(61 * GB, a, b)
    assert report.by_disk["/media/movies"].reserved == 41 * GB
    # 21 GB of A is copied in: only what is left of it stays reserved, not counted twice.
    report = _two_downloads(40 * GB, a, b)
    assert report.by_disk["/media/movies"].reserved == 20 * GB


def foresee_landings(*rows):
    return _two_downloads(61 * GB, *rows).by_disk["/media/movies"].landings


def test_a_covered_download_the_service_holds_for_space_is_asked_for_again():
    held = _row("A", size=41 * GB, state="importBlocked", download="a")
    held["statusMessages"] = [{"messages": ["Not enough free space"]}]
    incoming.room_made_for(
        "/media/movies",
        61 * GB,
        foresee_landings(_row("A", size=41 * GB, state="importPending", download="a")),
    )

    report = _two_downloads(20 * GB, held)

    assert [landing.download_id for landing in report.by_disk["/media/movies"].landings] == ["a"]
    assert report.by_disk["/media/movies"].reserved == 0


def test_a_download_for_an_untrusted_disk_costs_nothing_and_is_reported():
    untrusted = LibraryDisk(
        "/media/movies", ("1",), ("/media/movies",), 8000 * GB, 900 * GB, False, "empty"
    )
    report = foresee([ArrView("Radarr", [_row()], [LIBRARY], [])], [untrusted])
    assert report.by_disk == {} and [c.title for c in report.cannot_tell] == ["Film"]


def test_a_title_whose_folder_no_disk_covers_cannot_be_told():
    report = foresee([ArrView("Radarr", [_row(path="/elsewhere/Film")], [LIBRARY], [])], [])
    assert report.by_disk == {} and [c.title for c in report.cannot_tell] == ["Film"]


# ── Reading the services ──


class _Client:
    def __init__(self, queue, diskspace, imports, *, fails=False):
        self.queue, self.diskspace, self.imports, self.fails = queue, diskspace, imports, fails

    def get_queue(self):
        if self.fails:
            raise requests.ConnectionError("down")
        return self.queue

    def get_disk_space(self):
        return self.diskspace

    def _get_page(self, path):
        assert "eventType=3" in path
        return self.imports, len(self.imports)


def test_with_neither_service_set_up_nothing_is_coming(conn):
    report = incoming_by_disk(conn, "k" * 64, [LIBRARY_DISK])
    assert report.by_disk == {} and report.cannot_tell == ()


def test_each_service_is_read_and_one_that_cannot_be_reached_is_reported(conn, monkeypatch):
    radarr = _Client([_row(left=1 * GB)], [LIBRARY], _imported_from("/movies/dl"))
    monkeypatch.setattr(incoming, "build_radarr_from_db", lambda conn, key: radarr)
    monkeypatch.setattr(
        incoming, "build_sonarr_from_db", lambda conn, key: _Client([], [], [], fails=True)
    )
    report = incoming_by_disk(conn, "k" * 64, [LIBRARY_DISK])
    assert _bytes_on(report) == 11 * GB
    assert [c.title for c in report.cannot_tell] == ["Sonarr"]
