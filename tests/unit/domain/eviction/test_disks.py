"""Library folders grouped by disk, and disks that cannot be trusted."""

from __future__ import annotations

import errno
import json
import os
import shutil
import threading
from collections import namedtuple
from types import SimpleNamespace

import pytest

from mediaman.domain.engine.library import store
from mediaman.domain.eviction import disks as disks_module
from mediaman.domain.eviction.disks import (
    LibraryDisk,
    disk_name,
    disk_of_path,
    frees_now,
    library_disks,
    linked_titles,
)
from mediaman.domain.eviction.line import line_for
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.eviction.removed import begin_watch, save_watch
from mediaman.platform.storage import disk_reads
from mediaman.shared.audit import log_audit
from tests.helpers.factories import insert_media_item
from tests.helpers.mountinfo import container_mounts

_Usage = namedtuple("_Usage", "total used free")


@pytest.fixture(autouse=True)
def _fresh_reads():
    for reads in (disks_module._reads, disks_module._usage_reads, disks_module._link_reads):
        reads.reset()
    disks_module._links.clear()
    yield
    for reads in (disks_module._reads, disks_module._usage_reads, disks_module._link_reads):
        reads.reset()
    disks_module._links.clear()


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """Folders with a file in each, read as the disk named in ``readings``."""
    readings: dict[str, tuple[int, int]] = {}
    real = shutil.disk_usage

    def fake(path):
        for folder, (total, free) in readings.items():
            if str(path) == folder or str(path).startswith(folder + "/"):
                return _Usage(total, total - free, free)
        return real(path)

    monkeypatch.setattr(shutil, "disk_usage", fake)

    def make(name, total=None, free=None, *, filled=True):
        path = tmp_path / name
        path.mkdir()
        if filled:
            (path / "film.mkv").write_bytes(b"x")
        if total is not None:
            readings[str(path)] = (total, free)
        return str(path)

    return make


def _libraries(conn, ticked, paths):
    thresholds = {lib: {"path": path, "threshold": 90} for lib, path in paths.items()}
    for key, value in (("plex_libraries", ticked), ("disk_thresholds", thresholds)):
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, 'x')",
            (key, json.dumps(value)),
        )
    conn.commit()


def test_libraries_on_one_disk_share_an_entry_and_another_disk_has_its_own(conn, folders):
    movies = folders("movies", 4000, 900)
    tv = folders("tv", 4000, 900 + 1)
    other = folders("other", 2000, 100)
    _libraries(conn, ["1", "2", "3"], {"1": movies, "2": tv, "3": other})

    disks = library_disks(conn)

    shared = next(d for d in disks if movies in d.folders)
    assert set(shared.folders) == {movies, tv}
    assert set(shared.library_ids) == {"1", "2"}
    assert (shared.total_bytes, shared.free_bytes, shared.trusted) == (4000, 900, True)
    assert shared.disk_key == min(movies, tv)
    alone = next(d for d in disks if other in d.folders)
    assert (alone.library_ids, alone.free_bytes) == (("3",), 100)
    assert len(disks) == 2


def test_a_library_not_ticked_is_left_out(conn, folders):
    movies = folders("movies", 4000, 900)
    other = folders("other", 2000, 100)
    _libraries(conn, ["1"], {"1": movies, "2": other})

    assert [d.library_ids for d in library_disks(conn)] == [("1",)]


def test_a_missing_or_empty_folder_is_untrusted_and_joins_no_disk(
    conn, folders, tmp_path, monkeypatch
):
    movies = folders("movies", 4000, 900)
    monkeypatch.setattr(disks_module, "_device", lambda f: 2 if f.endswith("movies") else 1)
    # Same reading as movies: the mount point an unplugged volume leaves on the main disk.
    unplugged = folders("external", 4000, 900, filled=False)
    gone = str(tmp_path / "gone")
    insert_media_item(conn, id="t", file_path=f"{unplugged}/Show/s01e01.mkv")
    _libraries(conn, ["1", "2", "3"], {"1": movies, "2": unplugged, "3": gone})

    disks = {d.folders[0]: d for d in library_disks(conn)}

    assert disks[movies].trusted and disks[movies].library_ids == ("1",)
    assert not disks[unplugged].trusted and disks[unplugged].reason
    assert not disks[gone].trusted and disks[gone].library_ids == ("3",)


def test_an_empty_folder_beside_filled_ones_on_its_own_device_stays_trusted_and_named_alike(
    conn, folders
):
    tv = folders("tv", 4000, 900)
    anime = folders("anime", 4000, 900, filled=False)
    _libraries(conn, ["1", "2"], {"1": tv, "2": anime})

    (disk,) = library_disks(conn)

    assert disk.trusted and disk.folders == (anime, tv)


def _holds(conn, lib, media_type):
    insert_media_item(conn, id=f"{lib}-{media_type}", media_type=media_type, plex_library_id=lib)


def test_a_disk_is_named_by_what_its_libraries_hold_and_by_its_key_once_gone(
    conn, folders, devices
):
    movies = folders("movies", 2000, 100)
    tv = folders("tv", 4000, 900)
    anime = folders("anime", 4000, 900)
    devices.update({movies: 1, tv: 2, anime: 2})
    _libraries(conn, ["1", "2", "3"], {"1": movies, "2": tv, "3": anime})
    _holds(conn, "1", "movie")
    _holds(conn, "2", "tv_season")
    _holds(conn, "3", "anime_season")
    disks = library_disks(conn)

    assert sorted(d.name for d in disks) == ["Films", "TV & Anime"]
    assert disk_name(anime, disks) == "TV & Anime"
    # A folder that was a disk of its own while it could not be read.
    assert disk_name(tv, disks) == "TV & Anime"
    assert disk_name("/old/disk", disks) == "/old/disk"


def test_two_disks_holding_the_same_kind_are_told_apart_by_their_folders(conn, folders, devices):
    one = folders("films-a", 2000, 100)
    two = folders("films-b", 3000, 200)
    devices.update({one: 1, two: 2})
    _libraries(conn, ["1", "2"], {"1": one, "2": two})
    _holds(conn, "1", "movie")
    _holds(conn, "2", "movie")

    assert sorted(d.name for d in library_disks(conn)) == ["Films (films-a)", "Films (films-b)"]


def test_a_disk_whose_libraries_hold_nothing_yet_is_named_by_its_folder(conn, folders):
    anime = folders("anime", 4000, 900)
    _libraries(conn, ["1"], {"1": anime})

    assert [d.name for d in library_disks(conn)] == ["anime"]


def test_a_path_under_a_library_folder_is_on_that_folders_disk(conn, folders):
    movies = folders("movies", 4000, 900)
    other = folders("other", 2000, 100)
    _libraries(conn, ["1", "2"], {"1": movies, "2": other})
    disks = library_disks(conn)
    # A disk that reads the same: only the folder can tell them apart.
    twin = LibraryDisk("x", ("9",), ("/nowhere",), 4000, 900, True)

    assert disk_of_path(movies + "/Film (2020)/film.mkv", [*disks, twin]).folders == (movies,)


def test_a_path_whose_reading_matches_two_disks_is_on_none(conn, folders):
    movies = folders("movies", 4000, 900)
    tv = folders("tv", 4000, 900)
    _libraries(conn, ["1"], {"1": movies})
    disks = library_disks(conn)
    twin = LibraryDisk("x", ("9",), ("/nowhere",), 4000, 900, True)

    assert disk_of_path(tv, disks).folders == (movies,)
    assert disk_of_path(tv, [*disks, twin]) is None


@pytest.fixture
def hang(monkeypatch):
    """Make reads under a folder block until the test ends; returns the count of reads begun."""
    # Long enough for the folders that do answer to be read on a loaded machine.
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 1.0)
    release = threading.Event()
    begun: list[str] = []
    real_scandir, real_usage = os.scandir, shutil.disk_usage

    def blocked(target, hung):
        if str(target).startswith(hung):
            begun.append(str(target))
            release.wait(10)
            raise OSError("released")

    def make(hung):
        monkeypatch.setattr(os, "scandir", lambda p: (blocked(p, hung), real_scandir(p))[1])
        monkeypatch.setattr(shutil, "disk_usage", lambda p: (blocked(p, hung), real_usage(p))[1])
        return begun

    yield make
    release.set()


def test_a_folder_that_does_not_answer_is_untrusted_and_the_others_still_read(conn, folders, hang):
    movies = folders("movies", 4000, 900)
    stuck = folders("stuck", 2000, 100)
    _libraries(conn, ["1", "2"], {"1": movies, "2": stuck})
    hang(stuck)

    disks = {d.folders[0]: d for d in library_disks(conn)}

    assert disks[movies].trusted
    assert not disks[stuck].trusted and disks[stuck].reason == "the disk does not answer"
    assert disks[stuck].library_ids == ("2",)


def test_a_folder_still_stuck_is_not_read_again(conn, folders, hang):
    stuck = folders("stuck", 2000, 100)
    _libraries(conn, ["1"], {"1": stuck})
    begun = hang(stuck)

    for _ in range(3):
        assert not library_disks(conn)[0].trusted

    assert len(begun) == 1


def test_a_path_whose_disk_does_not_answer_is_on_no_disk(conn, folders, hang, tmp_path):
    movies = folders("movies", 4000, 900)
    _libraries(conn, ["1"], {"1": movies})
    disks = library_disks(conn)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    begun = hang(str(elsewhere))

    assert disk_of_path(str(elsewhere), disks) is None
    assert disk_of_path(str(elsewhere), disks) is None
    assert len(begun) == 1


# ── Telling disks apart ──


@pytest.fixture
def devices(monkeypatch):
    """Put folders on the device ids given; others keep their real one."""
    ids: dict[str, int] = {}
    real = disks_module._device

    def fake(folder):
        return ids.get(folder) or real(folder)

    monkeypatch.setattr(disks_module, "_device", fake)
    return ids


@pytest.fixture
def mounts(tmp_path, monkeypatch):
    """Write a mount table of ``(source, mount point, type)`` lines and read it."""
    table = tmp_path / "mounts"

    def write(*lines):
        table.write_text(
            "".join(
                f"{source} {os.path.realpath(point).replace(' ', chr(92) + '040')} {kind} rw 0 0\n"
                for source, point, kind in lines
            )
        )
        # Here and not at setup: ``container_mounts`` in a test's body makes a table too.
        monkeypatch.setattr(disks_module, "MOUNTS", str(table))

    return write


def test_two_drives_of_one_size_holding_the_same_free_space_stay_two_disks(
    conn, folders, devices, mounts
):
    movies = folders("movies", 4000, 900)
    tv = folders("tv", 4000, 900)
    devices.update({movies: 11, tv: 12})
    mounts(("/dev/sda1", movies, "ext4"), ("/dev/sdb1", tv, "ext4"))
    _libraries(conn, ["1", "2"], {"1": movies, "2": tv})

    assert sorted(d.folders for d in library_disks(conn)) == [(movies,), (tv,)]


def test_two_bind_mounts_with_one_device_id_and_two_drives_stay_two_disks(
    conn, folders, mounts, tmp_path, monkeypatch
):
    movies = folders("movies", 4000, 900)
    tv = folders("tv", 4000, 900)
    container_mounts(
        monkeypatch,
        tmp_path,
        "31 20 0:52 /Volumes/Disk1/Movies {base}/movies rw - virtiofs share rw",
        "32 20 0:52 /Volumes/Disk2/TV {base}/tv rw - virtiofs share rw",
    )
    mounts(("/dev/sda1", movies, "ext4"), ("/dev/sdb1", tv, "ext4"))
    _libraries(conn, ["1", "2"], {"1": movies, "2": tv})

    assert sorted(d.folders for d in library_disks(conn)) == [(movies,), (tv,)]


def test_mounts_of_one_filesystem_on_two_device_ids_are_one_disk(conn, folders, devices, mounts):
    movies = folders("movies", 4000, 900)
    tv = folders("tv", 4000, 900)
    devices.update({movies: 11, tv: 12})
    # btrfs subvolumes: one filesystem, a device id each.
    mounts(("/dev/sdb1", movies, "btrfs"), ("/dev/sdb1", tv, "btrfs"))
    _libraries(conn, ["1", "2"], {"1": movies, "2": tv})

    assert [d.folders for d in library_disks(conn)] == [tuple(sorted((movies, tv)))]


def test_a_library_on_a_pooled_filesystem_is_marked_pooled(conn, folders, mounts, tmp_path):
    pool = folders("pool media", 4000, 900)
    plain = folders("plain", 2000, 100)
    mounts(("/dev/sda1", str(tmp_path), "ext4"), ("mergerfs", pool, "fuse.mergerfs"))
    _libraries(conn, ["1", "2"], {"1": pool + "/", "2": plain})

    disks = {d.folders[0]: d for d in library_disks(conn)}

    assert disks[pool].pooled and disks[pool].trusted
    assert not disks[plain].pooled


def test_an_unraid_user_share_is_pooled(conn, folders, mounts):
    share = folders("user", 4000, 900)
    mounts(("shfs", share, "fuse.shfs"))
    _libraries(conn, ["1"], {"1": share + "/Movies"})
    os.mkdir(share + "/Movies")
    open(share + "/Movies/film.mkv", "wb").close()

    assert library_disks(conn)[0].pooled


def test_a_titles_links_are_read_once_until_its_files_or_stamp_change(tmp_path, monkeypatch):
    one = tmp_path / "a.mkv"
    one.write_bytes(b"x")
    os.link(one, tmp_path / "seed.mkv")
    reads: list[str] = []
    real = disks_module._has_links
    monkeypatch.setattr(disks_module, "_has_links", lambda p: reads.append(p) or real(p))

    first = linked_titles("d", {"t": ([str(one)], "scan1")})
    again = linked_titles("d", {"t": ([str(one)], "scan1")})
    restamped = linked_titles("d", {"t": ([str(one)], "scan2")})

    assert first == again == restamped == {"t": True}
    assert reads == [str(one), str(one)]


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(disks_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_a_file_that_gained_a_link_is_seen_after_an_hour(tmp_path, clock):
    one = tmp_path / "a.mkv"
    one.write_bytes(b"x")
    asked = {"t": ([str(one)], 1)}

    assert linked_titles("d", asked) == {"t": False}
    os.link(one, tmp_path / "seed.mkv")
    clock[0] += 3599
    assert linked_titles("d", asked) == {"t": False}
    clock[0] += 2
    assert linked_titles("d", asked) == {"t": True}


def test_a_file_whose_other_link_went_is_seen_after_five_minutes(tmp_path, clock):
    one = tmp_path / "a.mkv"
    one.write_bytes(b"x")
    os.link(one, tmp_path / "seed.mkv")
    asked = {"t": ([str(one)], 1)}

    assert linked_titles("d", asked) == {"t": True}
    (tmp_path / "seed.mkv").unlink()
    clock[0] += 299
    assert linked_titles("d", asked) == {"t": True}
    clock[0] += 2
    assert linked_titles("d", asked) == {"t": False}


def test_links_that_could_not_be_read_are_asked_again_and_stop_no_other_title(
    tmp_path, monkeypatch
):
    one, other = tmp_path / "a.mkv", tmp_path / "b.mkv"
    one.write_bytes(b"x")
    other.write_bytes(b"x")
    real = os.lstat
    fails = [True]

    def lstat(path, **kwargs):
        if fails[0] and os.fspath(path) == str(one):
            raise OSError(errno.ESTALE, "stale")
        return real(path, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    gone = str(tmp_path / "gone.mkv")
    asked = {"t": ([str(one)], 1), "u": ([str(other)], 1), "v": ([gone], 1)}

    assert linked_titles("d", asked) == {"t": None, "u": False, "v": False}
    fails[0] = False
    assert linked_titles("d", asked) == {"t": False, "u": False, "v": False}


def test_a_path_listed_twice_for_a_title_is_looked_at_once(tmp_path, monkeypatch):
    one = tmp_path / "a.mkv"
    one.write_bytes(b"x")
    reads: list[str] = []
    real = disks_module._has_links
    monkeypatch.setattr(disks_module, "_has_links", lambda p: reads.append(p) or real(p))

    linked_titles("d", {"t": ([str(one), str(one)], 1)})

    assert reads == [str(one)]


def test_a_scan_alone_has_no_file_looked_at_again(conn, tmp_path, monkeypatch):
    one, other = tmp_path / "a.mkv", tmp_path / "b.mkv"
    one.write_bytes(b"x")
    other.write_bytes(b"x")
    insert_media_item(conn, id="film", file_path=str(one), file_size_bytes=1)
    disk = LibraryDisk(str(tmp_path), ("1",), (str(tmp_path),), 10, 5, True)
    reads: list[str] = []
    real = disks_module._has_links
    monkeypatch.setattr(disks_module, "_has_links", lambda p: reads.append(p) or real(p))

    def look(change: str, value: object = None) -> list[str]:
        if change:
            conn.execute(f"UPDATE media_items SET {change} = ?", (value,))
        reads.clear()
        line_for(conn, disk, playing=PlayingNow(frozenset(), frozenset(), True), may={})
        return list(reads)

    assert look("") == [str(one)]
    assert look("last_scanned_at", "2030-01-01T00:00:00+00:00") == []
    assert look("file_size_bytes", 2) == [str(one)]
    assert look("file_path", str(other)) == [str(other)]


def test_links_on_a_mount_that_hangs_are_not_read_in_time_rather_than_none(monkeypatch):
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    release = threading.Event()
    monkeypatch.setattr(disks_module, "_has_links", lambda p: release.wait(5) and False)
    try:
        assert linked_titles("d", {"t": (["/hung/a.mkv"], 1)}) == {"t": None}
    finally:
        release.set()


def test_a_late_answer_for_one_titles_files_is_not_given_to_another(tmp_path, monkeypatch):
    linked = tmp_path / "linked.mkv"
    linked.write_bytes(b"x")
    os.link(linked, tmp_path / "copy.mkv")
    plain = tmp_path / "plain.mkv"
    plain.write_bytes(b"x")
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    release = threading.Event()
    real = disks_module._has_links

    def slow(path):
        if path == str(linked):
            release.wait(5)
        return real(path)

    monkeypatch.setattr(disks_module, "_has_links", slow)
    try:
        assert frees_now("d", [str(linked)]) is None
        release.set()
        for thread in threading.enumerate():
            if thread.name == "disk-read":
                thread.join(5)
                assert not thread.is_alive()
        assert frees_now("d", [str(plain)]) == 1
    finally:
        release.set()


def test_an_empty_folder_on_a_disk_that_holds_files_stays_trusted_beside_another_disk(
    conn, folders, devices, tmp_path
):
    movies = folders("movies", 2000, 100)
    tv = folders("tv", 4000, 900)
    anime = folders("anime", 4000, 900, filled=False)
    devices.update({movies: 1, tv: 2, anime: 2, str(tmp_path): 2})
    _libraries(conn, ["1", "2", "3"], {"1": movies, "2": tv, "3": anime})

    disks = {min(d.folders): d for d in library_disks(conn)}

    shared = disks[anime]
    assert shared.trusted and shared.folders == (anime, tv)
    assert shared.disk_key == anime


def test_an_empty_mount_with_titles_still_recorded_is_untrusted_though_a_populated_library_shares_its_device(
    conn, folders, devices, tmp_path
):
    movies = folders("movies", 4000, 900)
    tv = folders("tv", 4000, 900, filled=False)
    devices.update({movies: 1, tv: 1, str(tmp_path): 1})
    insert_media_item(conn, id="t", file_path=f"{tv}/Show/s01e01.mkv")
    _libraries(conn, ["1", "2"], {"1": movies, "2": tv})

    disks = {d.folders[0]: d for d in library_disks(conn)}

    assert disks[movies].trusted and disks[movies].folders == (movies,)
    assert not disks[tv].trusted and disks[tv].reason == "the folder is empty"


def test_an_empty_folder_with_titles_recorded_is_untrusted_with_no_other_library(conn, folders):
    tv = folders("tv", 4000, 900, filled=False)
    insert_media_item(conn, id="t", file_path=f"{tv}/Show/s01e01.mkv")
    _libraries(conn, ["1"], {"1": tv})

    (disk,) = library_disks(conn)

    assert not disk.trusted and disk.reason == "the folder is empty"


def test_a_folder_emptied_by_eviction_stays_trusted_while_its_evicted_rows_wait_for_a_scan(
    conn, folders, devices, tmp_path
):
    movies = folders("movies", 2000, 100)
    tv = folders("tv", 4000, 900)
    anime = folders("anime", 4000, 900, filled=False)
    devices.update({movies: 1, tv: 2, anime: 2, str(tmp_path): 2})
    insert_media_item(
        conn, id="gone", added_at="2026-01-01T00:00:00+00:00", file_path=f"{anime}/Show/s01.mkv"
    )
    log_audit(conn, "gone", "evicted", "to make room")
    insert_media_item(conn, id="near", file_path=f"{anime}-old/Show/s01e01.mkv")
    _libraries(conn, ["1", "2", "3"], {"1": movies, "2": tv, "3": anime})

    disks = {min(d.folders): d for d in library_disks(conn)}

    assert disks[anime].trusted and disks[anime].folders == (anime, tv)


def test_an_empty_folder_stays_untrusted_when_a_title_there_was_evicted_and_then_returned(
    conn, folders
):
    tv = folders("tv", 4000, 900, filled=False)
    insert_media_item(
        conn, id="back", added_at="2026-01-01T00:00:00+00:00", file_path=f"{tv}/Show/s01.mkv"
    )
    log_audit(conn, "back", "evicted", "to make room")
    conn.execute("UPDATE media_items SET added_at = '2999-01-01T00:00:00+00:00' WHERE id = 'back'")
    conn.commit()
    _libraries(conn, ["1"], {"1": tv})

    (disk,) = library_disks(conn)

    assert not disk.trusted


def test_an_empty_library_reached_by_a_link_is_untrusted_when_titles_are_recorded_under_the_target(
    conn, folders, tmp_path
):
    movies = folders("movies", 4000, 900)
    real = folders("real", 4000, 900, filled=False)
    link = tmp_path / "link"
    link.symlink_to(real)
    insert_media_item(conn, id="t", file_path=f"{real}/Show/s01e01.mkv")
    _libraries(conn, ["1", "2"], {"1": movies, "2": str(link)})

    disks = {d.folders[0]: d for d in library_disks(conn)}

    assert not disks[str(link)].trusted and disks[movies].trusted


def test_a_new_empty_library_with_no_titles_is_trusted_and_adds_no_disk(conn, folders):
    movies = folders("movies", 4000, 900)
    new = folders("new", 4000, 900, filled=False)
    _libraries(conn, ["1", "2"], {"1": movies, "2": new})

    (disk,) = library_disks(conn)

    assert disk.trusted and set(disk.folders) == {movies, new}


@pytest.mark.parametrize("left", [".mediaman-incoming", ".mediaman-root"])
def test_a_mount_point_holding_only_what_mediaman_made_is_untrusted_where_titles_are_recorded(
    conn, folders, left
):
    tv = folders("tv", 4000, 900, filled=False)
    os.mkdir(f"{tv}/{left}")
    insert_media_item(conn, id="t", file_path=f"{tv}/Show/s01e01.mkv")
    _libraries(conn, ["1"], {"1": tv})

    (disk,) = library_disks(conn)

    assert not disk.trusted and disk.reason == "the folder is empty"


def test_what_is_read_of_a_disk_is_of_the_files_asked_about(tmp_path, monkeypatch):
    ours, theirs = tmp_path / "ours", tmp_path / "theirs"
    ours.write_bytes(b"x")
    theirs.write_bytes(b"xxx")
    began, go_on = threading.Event(), threading.Event()
    real = os.lstat

    def slow(path, **where):
        if str(path) == str(theirs):
            began.set()
            go_on.wait(5)
        return real(path, **where)

    monkeypatch.setattr(os, "lstat", slow)
    other = threading.Thread(target=lambda: frees_now("d", [str(theirs)]))
    other.start()
    assert began.wait(5)
    threading.Timer(0.05, go_on.set).start()
    found = frees_now("d", [str(ours)])
    other.join()
    assert found == 1


def test_that_anothers_files_cannot_be_read_says_nothing_of_ones_own(tmp_path, monkeypatch):
    ours, theirs = tmp_path / "ours", tmp_path / "theirs"
    ours.write_bytes(b"x")
    theirs.write_bytes(b"xxx")
    os.link(theirs, tmp_path / "link")
    began, go_on = threading.Event(), threading.Event()
    real = os.lstat

    def slow(path, **where):
        if str(path) == str(theirs):
            began.set()
            go_on.wait(5)
        return real(path, **where)

    monkeypatch.setattr(os, "lstat", slow)
    found = []
    other = threading.Thread(target=lambda: found.append(frees_now("d", [str(theirs)])))
    other.start()
    assert began.wait(5)
    threading.Timer(0.05, go_on.set).start()
    assert frees_now("d", [str(ours)]) == 1
    other.join()
    assert found == [None], "the linked one still may not go"


def _root(conn, path, disk=None):
    root = store.add_root_folder(conn, "movie", path, "2026-01-01T00:00:00+00:00")
    if disk:
        disk_id = conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, 'x')",
            (disk, path),
        ).lastrowid
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1' WHERE id = ?",
            (disk_id, root),
        )
    conn.commit()
    return root


def test_with_more_than_one_disk_each_is_called_by_its_name(conn, folders):
    media, garage = folders("media", 4000, 900), folders("garage", 2000, 100)
    _libraries(conn, ["1"], {"1": media})
    _root(conn, media, "Media")
    _root(conn, garage, "Garage")

    assert sorted(d.name for d in library_disks(conn)) == ["Garage", "Media"]


def test_a_disk_is_keyed_by_its_oldest_folder(conn, folders):
    newer, older = folders("a-films", 4000, 900), folders("tv", 4000, 900)
    _root(conn, older)
    _libraries(conn, ["1", "2"], {"2": older, "1": newer})

    [disk] = library_disks(conn)

    assert disk.disk_key == older


@pytest.mark.parametrize(
    "stored",
    [
        "INSERT INTO eviction_notices (disk_key, kind) VALUES (?, 'stopped')",
        None,
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES (?, '2026-01-01', 1)",
    ],
    ids=["stop", "watch", "day"],
)
def test_a_disk_keeps_the_key_eviction_has_stored_something_under(conn, folders, stored):
    films, anime = folders("films", 4000, 900), folders("anime", 4000, 900)
    _root(conn, films)
    _libraries(conn, ["1", "2"], {"1": films, "2": anime})
    if stored:
        conn.execute(stored, (anime,))
    else:
        save_watch(conn, anime, begin_watch())

    [disk] = library_disks(conn)

    assert disk.disk_key == anime


def test_a_stop_outranks_a_days_count_under_another_folder(conn, folders):
    films, anime = folders("films", 4000, 900), folders("anime", 4000, 900)
    _root(conn, films)
    _libraries(conn, ["1", "2"], {"1": films, "2": anime})
    conn.execute("INSERT INTO eviction_days (disk_key, day) VALUES (?, '2026-01-01')", (films,))
    conn.execute("INSERT INTO eviction_notices (disk_key, kind) VALUES (?, 'stopped')", (anime,))

    [disk] = library_disks(conn)

    assert disk.disk_key == anime


def test_a_folder_whose_disk_fails_is_one_that_cannot_be_read(conn, folders, monkeypatch):
    films = folders("films", 4000, 900)
    _libraries(conn, ["1"], {"1": films})
    real = os.scandir

    def failing(path="."):
        if str(path) == films:
            raise OSError(errno.EIO, "I/O error")
        return real(path)

    monkeypatch.setattr(os, "scandir", failing)

    [disk] = library_disks(conn)

    assert disk.reason == "the folder cannot be read"
