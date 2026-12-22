"""Eviction while the download engine is on: it stays on without Radarr or Sonarr, reads what
downloads and what lands where from the engine, asks the engine whether a title could come back,
and evicts through it; while the engine is not running yet it evicts nothing."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import EpisodeRef, Landing, QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.eviction import copies, incoming, run
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.copies import CopyResult, check_ahead, check_now
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.line import GB, line_for
from mediaman.domain.eviction.playing import PlayingNow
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
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    monkeypatch.setattr(copies, "_last_search", None)
    monkeypatch.setattr(run, "_last_in_full", None)
    incoming.forget_room_made()
    yield
    incoming.forget_room_made()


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
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


@pytest.fixture
def no_arr():
    boom = AssertionError("an arr client was built")
    with (
        patch.object(run, "build_radarr_from_db", side_effect=boom),
        patch.object(run, "build_sonarr_from_db", side_effect=boom),
        patch.object(copies, "build_radarr_from_db", side_effect=boom),
        patch.object(copies, "build_sonarr_from_db", side_effect=boom),
    ):
        yield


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


# --- Eviction stays on without Radarr or Sonarr ---------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(None, ("off", False)), ("shadow", ("off", False)), ("on", ("on", True))],
)
def test_with_no_arr_set_up_eviction_stays_on_only_while_the_engine_is(
    conn, monkeypatch, mode, expected
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    cfg = read_eviction_config(conn)

    assert (cfg.mode, cfg.evict_only_recoverable) == expected


# --- What lands where ------------------------------------------------------------------------


def test_an_engine_download_counts_against_the_disk_its_title_folder_is_on(root):
    disk = _disk(root)
    landing = Landing("ref-1", FILM, "Glass Harbour", f"{root}/movies/Glass Harbour (2020)", 5)
    lost = Landing("ref-2", OTHER, "Paper Lanterns", "/nowhere/Paper Lanterns (2021)", 7)

    report = incoming.foresee_engine({str(root): (landing,), "/nowhere": (lost,)}, [disk])

    assert [(x.title, x.bytes) for x in report.by_disk[str(root)].landings] == [
        ("Glass Harbour", 5)
    ]
    assert [c.title for c in report.cannot_tell] == ["Paper Lanterns"]


def test_a_download_room_was_made_for_is_not_asked_for_again(root):
    disk = _disk(root)
    landing = Landing("ref-1", FILM, "Glass Harbour", f"{root}/movies/Glass Harbour (2020)", 5)
    first = incoming.foresee_engine({str(root): (landing,)}, [disk])
    incoming.room_made_for(str(root), disk.free_bytes, first.by_disk[str(root)].landings)

    again = incoming.foresee_engine({str(root): (landing,)}, [disk])

    assert str(root) not in again.by_disk


# --- The line ----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_judge_the_line_by_arr_ids_and_never_ask_the_engine(
    conn, root, monkeypatch, mode
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    _movie(conn, "film", f"{root}/film.mkv", tmdb_id=FILM.tmdb_id)

    assert _status(conn, root)["film"] == ("not_reclaimable", "not_in_arr")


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


def test_a_title_the_engine_could_fetch_again_is_found_and_the_answer_kept(conn, fake, no_arr):
    insert_settings(conn, evict_only_recoverable="true")
    _fetch(fake, _release(FILM))
    fake.offer(_release(FILM, "g2"))
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)

    assert check_now(conn, "film", secret_key="s", now=NOW) == CopyResult(True)
    assert conn.execute("SELECT found FROM copy_checks").fetchone()[0] == 1


def test_a_title_the_engine_does_not_track_is_answered_whatever_the_pace_allows(
    conn, fake, monkeypatch, no_arr
):
    insert_settings(conn, evict_only_recoverable="true")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)
    monkeypatch.setattr(copies, "_last_search", 1000.0)

    answered = check_ahead(conn, [["film"]], secret_key="s", now=NOW, clock=lambda: 1000.0)

    assert answered == {"film": CopyResult(False, "not_tracked")}


def test_a_title_the_engine_did_not_track_is_asked_again_once_it_does(conn, fake, no_arr):
    insert_settings(conn, evict_only_recoverable="true")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)
    check_ahead(conn, [["film"]], secret_key="s", now=NOW)
    _fetch(fake, _release(FILM))
    fake.offer(_release(FILM, "g2"))

    answered = check_ahead(conn, [["film"]], secret_key="s", now=NOW, clock=lambda: 1e9)

    assert answered == {"film": CopyResult(True)}


def test_while_the_engine_starts_no_copy_is_found_and_no_answer_is_kept(conn, monkeypatch, no_arr):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    insert_settings(conn, evict_only_recoverable="true")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)

    assert not check_now(conn, "film", secret_key="s", now=NOW).found
    assert conn.execute("SELECT COUNT(*) FROM copy_checks").fetchone()[0] == 0


def test_an_engine_that_cannot_reach_an_indexer_keeps_no_answer(conn, fake, no_arr):
    insert_settings(conn, evict_only_recoverable="true")
    _fetch(fake, _release(FILM))
    fake.set_trouble("timed out")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)

    assert not check_now(conn, "film", secret_key="s", now=NOW).found
    assert conn.execute("SELECT COUNT(*) FROM copy_checks").fetchone()[0] == 0


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_ask_radarr_for_a_copy_and_never_the_engine(conn, monkeypatch, mode):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    insert_settings(conn, evict_only_recoverable="true", radarr_url="http://r", radarr_api_key="k")
    _movie(conn, "film", "/media/film.mkv", tmdb_id=FILM.tmdb_id)
    conn.execute("UPDATE media_items SET radarr_id = 5")
    conn.commit()

    class Radarr:
        def find_releases(self, **ids):
            return []

    with patch.object(copies, "build_radarr_from_db", return_value=Radarr()):
        assert check_now(conn, "film", secret_key="s", now=NOW) == CopyResult(False, "none_found")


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
        sleep=lambda s: None,
    )


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_read_radarr_and_sonarr_and_never_the_engine(
    conn, root, full_disk, monkeypatch, mode
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    asked = []
    monkeypatch.setattr(run, "_arr_clients", lambda c, k: asked.append(k) or {"Radarr": None})

    assert _pass(conn)
    assert asked == ["secret"]


def test_while_the_engine_starts_the_pass_evicts_nothing(
    conn, root, full_disk, monkeypatch, no_arr
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    path = root / "film.mkv"
    path.write_bytes(b"x")
    _movie(conn, "film", str(path), tmdb_id=FILM.tmdb_id)

    assert _pass(conn)
    assert path.exists()


def test_a_pass_evicts_through_the_engine_until_the_disk_has_room(
    conn, root, full_disk, fake, no_arr
):
    (path,) = _fetch(fake, _release(FILM))
    full_disk[path] = 10 * GB
    _movie(conn, "film", path, tmdb_id=FILM.tmdb_id)

    assert _pass(conn)

    assert not os.path.exists(path)
    assert fake.states([FILM])[FILM].evicted
    evicted = conn.execute("SELECT media_item_id FROM audit_log WHERE action = 'evicted'")
    assert [r[0] for r in evicted] == ["film"]


def test_a_title_whose_file_could_not_be_removed_is_not_counted_as_freed(
    conn, root, full_disk, fake, no_arr, monkeypatch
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
