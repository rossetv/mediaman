"""Eviction and the download engine: what downloads and what lands where is read from it, it is
asked whether a title could come back, and titles are evicted through it; while it is off or not
running yet nothing is evicted."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import DiskUse, EpisodeRef, Landing, QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.eviction import copies, incoming, run
from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.copies import CopyResult, check_ahead, check_now
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.line import GB, line_for
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.platform.storage import deletion as storage_deletion
from tests.helpers.factories import insert_media_item, insert_settings

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
NOBODY = PlayingNow(frozenset(), frozenset(), True)
CHECKED = EvictionConfig("on", 20, 250, True, True)
FILM = TitleKey("movie", 603)
OTHER = TitleKey("movie", 604)
SHOW = TitleKey("tv", 701)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _seam(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])
    monkeypatch.setattr(copies, "_last_search", None)
    monkeypatch.setattr(run, "_last_in_full", None)


@pytest.fixture
def root(tmp_path, monkeypatch):
    lib = tmp_path / "media"
    lib.mkdir()
    (lib / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(lib))
    return lib


@pytest.fixture
def fake(root, monkeypatch):
    engine = FakeEngine(
        now=NOW,
        roots={"movie": str(root / "movies"), "tv": str(root / "tv"), "anime": str(root / "an")},
    )
    engine.know_movie(FILM.tmdb_id, "Glass Harbour", year=2020)
    engine.know_movie(OTHER.tmdb_id, "Paper Lanterns", year=2021)
    aired = date(2025, 1, 1)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [aired], 2: [aired]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def _fetch(engine, release, *, finish=True) -> list[str]:
    """Download *release* for its title; with *finish*, into the library, files on disk."""
    engine.add_title(release.key)
    engine.offer(release)
    engine.run_searches()
    if not finish:
        return []
    engine.finish(next(q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING))
    paths = [f.path for f in engine.files_of(release.key)]
    for path in paths:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.truncate(10 * GB)
    return paths


def _release(key, guid="g1", **fields):
    return Release(
        key, guid, 1, "Indexer One", f"Title.{key.tmdb_id}", "1080p", 10 * GB, 3, **fields
    )


def _movie(conn, media_id, path, *, tmdb_id, days=100):
    insert_media_item(
        conn,
        id=media_id,
        plex_rating_key=media_id,
        title=media_id,
        added_at=(NOW - timedelta(days=days)).isoformat(),
        file_path=path,
        file_size_bytes=10 * GB,
    )
    conn.execute(
        "UPDATE media_items SET tmdb_id = ?, tracked_files = ? WHERE id = ?",
        (tmdb_id, json.dumps([{"path": path, "size": 10 * GB}]), media_id),
    )
    conn.commit()


def _disk(root, free=100 * GB) -> LibraryDisk:
    return LibraryDisk(str(root), ("1",), (str(root),), 1000 * GB, free, True)


def _status(conn, root, *, queue=(), cfg=CHECKED):
    line = line_for(conn, _disk(root), playing=NOBODY, queue=queue, cfg=cfg, now=NOW)
    return {c.media_item_id: (c.status, c.reason) for c in line}


# --- What lands where ------------------------------------------------------------------------


def test_an_engine_download_counts_against_the_disk_its_title_folder_is_on(root):
    disk = _disk(root)
    landing = Landing("ref-1", FILM, "Glass Harbour", f"{root}/movies/Glass Harbour (2020)", 5)
    lost = Landing("ref-2", OTHER, "Paper Lanterns", "/nowhere/Paper Lanterns (2021)", 7)

    report = incoming.foresee_engine(
        {str(root): (landing,), "/nowhere": (lost,)},
        [disk],
        {"ref-1": (DiskUse(str(root), 5),), "ref-2": (DiskUse("/nowhere", 7),)},
    )

    assert [(x.title, x.bytes) for x in report.by_disk[str(root)].landings] == [
        ("Glass Harbour", 5)
    ]
    assert [c.title for c in report.cannot_tell] == ["Paper Lanterns"]


# --- The line ----------------------------------------------------------------------------------


def test_while_the_engine_starts_the_line_holds_every_title(conn, root, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _movie(conn, "film", f"{root}/film.mkv", tmdb_id=FILM.tmdb_id)

    assert _status(conn, root)["film"] == ("downloading", "queue_unreadable")


def test_a_title_the_engine_does_not_track_cannot_come_back(conn, root, fake):
    _fetch(fake, _release(FILM))
    _movie(conn, "tracked", f"{root}/tracked.mkv", tmdb_id=FILM.tmdb_id)
    _movie(conn, "untracked", f"{root}/untracked.mkv", tmdb_id=OTHER.tmdb_id)

    status = _status(conn, root)

    assert status["tracked"] == ("unchecked", None)
    assert status["untracked"] == ("not_reclaimable", "not_tracked")


def test_a_title_the_engine_downloads_is_held_but_one_it_only_searches_for_is_not(conn, root, fake):
    _fetch(fake, _release(FILM), finish=False)
    fake.add_title(OTHER)
    _movie(conn, "downloading", f"{root}/a.mkv", tmdb_id=FILM.tmdb_id)
    _movie(conn, "searching", f"{root}/b.mkv", tmdb_id=OTHER.tmdb_id)

    status = _status(conn, root, queue=fake.queue())

    assert status["downloading"] == ("downloading", None)
    assert status["searching"][0] != "downloading"


@pytest.mark.parametrize("cfg", [CHECKED, EvictionConfig("on", 20, 250, True, False)])
def test_a_title_with_no_tmdb_id_the_engine_downloads_is_found_by_its_folder_and_held(
    conn, root, fake, cfg
):
    _fetch(fake, _release(FILM), finish=False)
    folder = fake.title_for("movie", tmdb_id=FILM.tmdb_id).folder
    _movie(conn, "downloading", f"{folder}/Glass Harbour.mkv", tmdb_id=None)

    status = _status(conn, root, queue=fake.queue(), cfg=cfg)

    assert status["downloading"] == ("downloading", None)


def test_only_the_season_the_engine_downloads_is_held(conn, root, fake):
    _fetch(fake, _release(SHOW, episodes=(EpisodeRef(1, 1),)), finish=False)
    for number in (1, 2):
        insert_media_item(
            conn,
            id=f"s{number}",
            plex_rating_key=f"s{number}",
            title=f"Season {number}",
            media_type="season",
            show_title="Salt Road",
            show_rating_key=f"show{number}",
            season_number=number,
            added_at=(NOW - timedelta(days=100)).isoformat(),
            file_path=f"{root}/Salt Road/Season {number}",
            file_size_bytes=10 * GB,
        )
    conn.execute("UPDATE media_items SET tmdb_id = ?", (SHOW.tmdb_id,))
    conn.commit()

    status = _status(conn, root, queue=fake.queue())

    assert status["s1"] == ("downloading", None)
    assert status["s2"][0] != "downloading"


# --- Whether a title could come back ---------------------------------------------------------


def test_a_title_the_engine_could_fetch_again_is_found_and_the_answer_kept(conn, fake):
    insert_settings(conn, evict_only_recoverable="true")
    _fetch(fake, _release(FILM))
    fake.offer(_release(FILM, "g2"))
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)

    assert check_now(conn, "film", now=NOW) == CopyResult(True)
    assert conn.execute("SELECT found FROM copy_checks").fetchone()[0] == 1


def test_a_title_the_engine_does_not_track_is_answered_whatever_the_pace_allows(
    conn, fake, monkeypatch
):
    insert_settings(conn, evict_only_recoverable="true")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)
    monkeypatch.setattr(copies, "_last_search", 1000.0)

    answered = check_ahead(conn, [["film"]], now=NOW, clock=lambda: 1000.0)

    assert answered == {"film": CopyResult(False, "not_tracked")}


def test_a_title_the_engine_did_not_track_is_asked_again_once_it_does(conn, fake):
    insert_settings(conn, evict_only_recoverable="true")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)
    check_ahead(conn, [["film"]], now=NOW)
    _fetch(fake, _release(FILM))
    fake.offer(_release(FILM, "g2"))

    answered = check_ahead(conn, [["film"]], now=NOW, clock=lambda: 1e9)

    assert answered == {"film": CopyResult(True)}


@pytest.mark.parametrize("mode", ["off", "on"])  # on: not running yet
def test_without_a_running_engine_no_copy_is_found_and_no_answer_is_kept(conn, monkeypatch, mode):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    insert_settings(conn, evict_only_recoverable="true")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)

    assert not check_now(conn, "film", now=NOW).found
    assert conn.execute("SELECT COUNT(*) FROM copy_checks").fetchone()[0] == 0


def test_an_engine_that_cannot_reach_an_indexer_keeps_no_answer(conn, fake):
    insert_settings(conn, evict_only_recoverable="true")
    _fetch(fake, _release(FILM))
    fake.set_trouble("timed out")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)

    assert not check_now(conn, "film", now=NOW).found
    assert conn.execute("SELECT COUNT(*) FROM copy_checks").fetchone()[0] == 0


# --- The pass ----------------------------------------------------------------------------------


@pytest.fixture
def full_disk(conn, root, monkeypatch):
    """A disk 5 GB short of its keep-free amount, its free space rising as titles go."""
    files: dict[str, int] = {}

    def free(folder: str) -> int:
        return 15 * GB + sum(size for path, size in files.items() if not os.path.exists(path))

    monkeypatch.setattr(run, "library_disks", lambda conn: [_disk(root, 15 * GB)])
    monkeypatch.setattr(run, "_free_now", free)
    insert_settings(
        conn,
        plex_libraries='["1"]',
        keep_free_gb="20",
        eviction_mode="on",
        evict_only_recoverable="false",
    )
    return files


def _pass(conn):
    return run.run_eviction(
        conn,
        "secret",
        now=NOW,
        read_sessions=lambda: [],
        read_libraries=lambda: {"1": "movie"},
    )


@pytest.mark.parametrize("mode", ["off", "on"])  # on: not running yet
def test_without_a_running_engine_the_pass_evicts_nothing(conn, root, full_disk, monkeypatch, mode):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    if mode != "on":
        monkeypatch.setattr(current, "_published", [_Boom()])
    path = root / "film.mkv"
    path.write_bytes(b"x")
    _movie(conn, "film", str(path), tmdb_id=FILM.tmdb_id)

    assert _pass(conn)
    assert path.exists()


@pytest.mark.parametrize("mode", ["off"])
def test_with_downloads_off_the_pass_lets_its_notices_go_but_a_stopped_disk_stays(
    conn, full_disk, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    for disk, kind in (("one", "waiting"), ("two", "stopped")):
        conn.execute(
            "INSERT INTO eviction_notices (disk_key, kind, updated_at) VALUES (?, ?, '2026-01-01')",
            (disk, kind),
        )
    conn.commit()

    assert _pass(conn)

    assert [r[0] for r in conn.execute("SELECT kind FROM eviction_notices")] == ["stopped"]


def test_a_pass_evicts_through_the_engine_until_the_disk_has_room(conn, root, full_disk, fake):
    (path,) = _fetch(fake, _release(FILM))
    full_disk[path] = 10 * GB
    _movie(conn, "film", path, tmdb_id=FILM.tmdb_id)

    assert _pass(conn)

    assert not os.path.exists(path)
    assert fake.states([FILM])[FILM].evicted
    evicted = conn.execute("SELECT media_item_id FROM audit_log WHERE action = 'evicted'")
    assert [r[0] for r in evicted] == ["film"]


def test_a_title_whose_file_could_not_be_removed_is_not_counted_as_freed(
    conn, root, full_disk, fake, monkeypatch
):
    (path,) = _fetch(fake, _release(FILM))
    full_disk[path] = 10 * GB
    _movie(conn, "film", path, tmdb_id=FILM.tmdb_id)
    real = storage_deletion._unlink_regular_file

    def refused(target, roots):
        if str(target) == path:
            raise PermissionError(13, "Permission denied", str(target))
        return real(target, roots)

    monkeypatch.setattr(storage_deletion, "_unlink_regular_file", refused)

    _pass(conn)

    assert os.path.exists(path)
    assert not fake.states([FILM])[FILM].evicted
    evicted = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'evicted'")
    assert evicted.fetchone()[0] == 0
    counted = conn.execute("SELECT COALESCE(SUM(evicted_bytes), 0) FROM eviction_days")
    assert counted.fetchone()[0] == 0


def test_room_is_made_again_once_for_a_download_whose_import_found_none(
    conn, root, full_disk, fake
):
    conn.execute("UPDATE settings SET value = '10' WHERE key = 'keep_free_gb'")
    third = TitleKey("movie", 605)
    fake.know_movie(third.tmdb_id, "Tin Orchard", year=2022)
    for media_id, key, days in (("older", FILM, 300), ("newer", third, 200)):
        (path,) = _fetch(fake, _release(key, guid=media_id))
        full_disk[path] = 10 * GB
        _movie(conn, media_id, path, tmdb_id=key.tmdb_id, days=days)
    fake.add_title(OTHER)
    release = _release(OTHER, guid="held")
    fake.offer(release)
    ref = fake.grab(release)
    # Room was made for it, then something else took the space: its import finds none.
    fake.hold(ref, "no_room: 9 bytes needed, 1 free")

    assert _pass(conn)
    assert _pass(conn)

    evicted = conn.execute("SELECT media_item_id FROM audit_log WHERE action = 'evicted'")
    assert [r[0] for r in evicted] == ["older"]


@pytest.mark.parametrize(("where", "evicted"), [("this disk", []), ("another disk", ["older"])])
def test_an_unfinished_eviction_holds_back_asking_again_on_its_own_disk_alone(
    conn, root, full_disk, fake, monkeypatch, where, evicted
):
    conn.execute("UPDATE settings SET value = '10' WHERE key = 'keep_free_gb'")
    other = root.parent / "other"
    other.mkdir()
    disks = [_disk(root, 15 * GB), LibraryDisk(str(other), ("2",), (str(other),), 100, 100, True)]
    monkeypatch.setattr(run, "library_disks", lambda conn: disks)
    (path,) = _fetch(fake, _release(FILM))
    full_disk[path] = 10 * GB
    _movie(conn, "older", path, tmdb_id=FILM.tmdb_id, days=300)
    stuck = root if where == "this disk" else other
    insert_media_item(
        conn, id="stuck", plex_rating_key="stuck", plex_library_id=2,
        file_path=f"{stuck}/stuck.mkv",
    )  # fmt: skip
    schedule_eviction(conn, "stuck", "for:Something", NOW.isoformat())
    # It has removed a file of the title, whose space may not be back yet.
    conn.execute(
        "UPDATE scheduled_actions SET removed_files = ?",
        (json.dumps({"paths": [f"{stuck}/other.mkv"], "bytes": 5 * GB}),),
    )
    conn.commit()
    fake.add_title(OTHER)
    release = _release(OTHER, guid="held")
    fake.offer(release)
    ref = fake.grab(release)
    fake.hold(ref, "no_room: 9 bytes needed, 1 free")

    assert _pass(conn)

    rows = conn.execute(
        "SELECT media_item_id FROM audit_log WHERE action = 'evicted' AND media_item_id = 'older'"
    )
    assert [r[0] for r in rows] == evicted


# --- Which title of the engine's a library item is -------------------------------------------


def _show_season(conn, number, paths, folder, *, tmdb_id, tvdb_id=9701):
    key = f"s{number}"
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=f"Season {number}",
        media_type="tv_season",
        show_title="Salt Road",
        show_rating_key="show",
        season_number=number,
        added_at=(NOW - timedelta(days=100)).isoformat(),
        file_path=f"{folder}/Season {number}",
        file_size_bytes=10 * GB,
    )
    conn.execute(
        "UPDATE media_items SET tmdb_id = ?, tvdb_id = ?, tracked_files = ? WHERE id = ?",
        (tmdb_id, tvdb_id, json.dumps([{"path": p, "size": 10 * GB} for p in paths]), key),
    )
    conn.commit()


def test_a_show_plex_gives_another_tmdb_id_is_the_engines_by_its_tvdb_id(conn, root, fake):
    fake.add_title(SHOW)
    folder = fake.title_for("tv", tmdb_id=SHOW.tmdb_id).folder
    _show_season(conn, 1, [f"{folder}/Season 1/e1.mkv"], folder, tmdb_id=999)

    assert _status(conn, root)["s1"] == ("unchecked", None)


@pytest.mark.parametrize("cfg", [CHECKED, EvictionConfig("on", 20, 250, True, False)])
def test_a_show_plex_gives_another_tmdb_id_is_held_while_it_downloads(conn, root, fake, cfg):
    _fetch(fake, _release(SHOW, episodes=(EpisodeRef(1, 1),)), finish=False)
    folder = fake.title_for("tv", tmdb_id=SHOW.tmdb_id).folder
    _show_season(conn, 1, [f"{folder}/Season 1/e1.mkv"], folder, tmdb_id=999)

    status = _status(conn, root, queue=fake.queue(), cfg=cfg)

    assert status["s1"] == ("downloading", None)


@pytest.mark.parametrize("tmdb_id", [None, OTHER.tmdb_id], ids=["no id", "an id it lacks"])
def test_a_film_that_only_lies_in_another_films_folder_is_not_that_film(conn, fake, root, tmdb_id):
    insert_settings(conn, evict_only_recoverable="true")
    _fetch(fake, _release(FILM))
    fake.offer(_release(FILM, "g2"))
    folder = fake.title_for("movie", tmdb_id=FILM.tmdb_id).folder
    _movie(conn, "stranger", f"{folder}/Stranger.mkv", tmdb_id=tmdb_id)

    assert _status(conn, root)["stranger"] == ("not_reclaimable", "not_tracked")
    assert check_now(conn, "stranger", now=NOW) == CopyResult(False, "not_tracked")


def test_a_film_with_no_id_whose_file_is_on_a_titles_record_is_that_title(conn, fake, root):
    insert_settings(conn, evict_only_recoverable="true")
    (path,) = _fetch(fake, _release(FILM))
    fake.offer(_release(FILM, "g2"))
    _movie(conn, "film", path, tmdb_id=None)

    assert _status(conn, root)["film"] == ("unchecked", None)
    assert check_now(conn, "film", now=NOW) == CopyResult(True)


def test_a_pass_evicts_the_last_season_of_a_show_plex_gives_another_tmdb_id(
    conn, root, full_disk, fake
):
    conn.execute("UPDATE settings SET value = 'true' WHERE key = 'evict_only_recoverable'")
    for season in (1, 2):
        _fetch(fake, _release(SHOW, f"g{season}", episodes=(EpisodeRef(season, 1),)))
    paths = {s: [f.path for f in fake.files_of(SHOW, s)] for s in (1, 2)}
    folder = fake.title_for("tv", tmdb_id=SHOW.tmdb_id).folder
    for season in (1, 2):
        fake.offer(_release(SHOW, f"again{season}", episodes=(EpisodeRef(season, 1),)))
        full_disk.update(dict.fromkeys(paths[season], 10 * GB))
        _show_season(conn, season, paths[season], folder, tmdb_id=999)

    assert _pass(conn)

    assert not any(os.path.exists(p) for p in paths[2])
    assert all(os.path.exists(p) for p in paths[1])
    assert fake.files_of(SHOW, 2) == ()
    assert [f.path for f in fake.files_of(SHOW, 1)] == paths[1]
