"""The dates the scan stores: the download engine's import dates, matched onto Plex's paths."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner.arr_dates import ArrDateCache
from mediaman.domain.library.scanner.fetch import PlexItemFetch
from mediaman.domain.library.scanner.phases.upsert import upsert_item
from tests.helpers.factories import insert_media_item

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
OLDER = datetime(2024, 1, 15, 10, 0, tzinfo=UTC)
NEWER = datetime(2026, 2, 1, 8, 0, tzinfo=UTC)


class _Stamped:
    """An engine that holds files at the dates given."""

    def __init__(self, dates: dict[str, datetime]) -> None:
        self._dates = dates
        self.reads = 0

    def imported_at(self) -> dict[str, datetime]:
        self.reads += 1
        return self._dates


def _on(monkeypatch, engine) -> None:
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])


def _holding(monkeypatch, dates: dict[str, datetime]) -> ArrDateCache:
    _on(monkeypatch, _Stamped(dates))
    return ArrDateCache()


@pytest.mark.parametrize(
    ("engine_path", "plex_path"),
    [
        # Plex and mediaman mount one library under different roots.
        ("/tv/Show/Season 01/e1.mkv", "/Volumes/disk/media/tv/Show/Season 01"),
        ("/data/media/tv/Show/Season 01/e1.mkv", "/tv/Show/Season 01"),
        ("/data/media/tv/Show/e1.mkv", "/Volumes/disk/media/tv/Show"),
        ("/movies/Film (2020)/F.mkv", "/data/media/movies/Film (2020)/F.mkv"),
        # No folder between a generic root and the titles.
        ("/data/F (2020)/F.mkv", "/media/F (2020)/F.mkv"),
        ("/share/F (2020)/F.mkv", "/data/F (2020)/F.mkv"),
        ("/data/F.mkv", "/media/F.mkv"),
        ("/data/Show/Season 1/e1.mkv", "/media/Show/Season 1"),
    ],
)
def test_a_plex_path_takes_the_engines_date_under_another_root(monkeypatch, engine_path, plex_path):
    cache = _holding(monkeypatch, {engine_path: NEWER})

    assert cache.get(plex_path) == NEWER.isoformat()


@pytest.mark.parametrize(
    ("engine_path", "plex_path"),
    [
        ("/tv/Show/Season 01/e1.mkv", "/media/anime/Show/Season 01"),
        ("/F.mkv", "/movies/Other/F.mkv"),
    ],
    ids=["same_show_in_another_library", "a_bare_file_name"],
)
def test_a_date_is_not_taken_for_another_title(monkeypatch, engine_path, plex_path):
    cache = _holding(monkeypatch, {engine_path: NEWER})

    assert cache.get(plex_path) is None
    assert not cache.date_unknown(plex_path, movie=False)


def test_of_two_dates_for_one_path_the_newer_is_given(monkeypatch):
    cache = _holding(
        monkeypatch,
        {"/movies/Film (2020)/F.mkv": NEWER, "/data/movies/Film (2020)/F.mkv": OLDER},
    )

    assert cache.get("/media/movies/Film (2020)/F.mkv") == NEWER.isoformat()


def test_the_engine_is_read_once_and_only_when_a_date_is_asked_for(monkeypatch):
    engine = _Stamped({})
    _on(monkeypatch, engine)
    cache = ArrDateCache()
    assert engine.reads == 0

    cache.get("/movies/A/a.mkv")
    cache.ensure_loaded()

    assert engine.reads == 1


def test_a_file_is_dated_by_the_engine_and_a_season_by_its_newest_episode(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [None, None]})
    engine.add_title(FILM)
    engine.add_title(SHOW)
    film = Release(FILM, "f", 1, "Indexer A", "Paper.Lanterns.2024", "WEBDL-1080p", 1_000, 2)
    engine.offer(film)
    engine.finish(engine.grab(film))
    for number in (1, 2):
        engine.advance(timedelta(days=1))
        episode = Release(
            SHOW,
            f"e{number}",
            1,
            "Indexer A",
            f"Salt.Road.S01E0{number}",
            "WEBDL-1080p",
            1_000,
            2,
            episodes=(EpisodeRef(1, number),),
        )
        engine.offer(episode)
        engine.finish(engine.grab(episode))
    _on(monkeypatch, engine)
    cache = ArrDateCache()

    film_path = "/Volumes/disk/library/movies/Paper Lanterns (2024)/Paper.Lanterns.2024.mkv"
    season = "/Volumes/disk/library/tv/Salt Road/Season 01"
    assert cache.get(film_path) == NOW.isoformat()
    assert cache.get(season) == (NOW + timedelta(days=2)).isoformat()


def test_files_the_first_run_import_stamped_with_one_moment_are_left_to_plex_dates(monkeypatch):
    adopted = datetime(2026, 3, 9, 8, 0, tzinfo=UTC)
    cache = _holding(
        monkeypatch,
        {
            "/library/movies/Old Film (2001)/f.mkv": adopted,
            "/library/movies/Older Film (1999)/f.mkv": adopted,
            "/library/movies/New Film (2026)/f.mkv": NEWER,
            # Two episodes of one season stamped alike are one import, not an adoption.
            "/library/tv/Show/Season 01/e1.mkv": NEWER + timedelta(days=1),
            "/library/tv/Show/Season 01/e2.mkv": NEWER + timedelta(days=1),
        },
    )

    assert cache.get("/library/movies/Old Film (2001)/f.mkv") is None
    assert cache.get("/library/movies/Older Film (1999)/f.mkv") is None
    assert cache.get("/library/movies/New Film (2026)/f.mkv") == NEWER.isoformat()
    assert cache.get("/library/tv/Show/Season 01") == (NEWER + timedelta(days=1)).isoformat()
    # Plex's date is the real one, so a deletion need not wait for them.
    assert not cache.date_unknown("/library/movies/Old Film (2001)/f.mkv", movie=True)


class _Failing:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def imported_at(self):
        raise self.error


@pytest.mark.parametrize(
    ("mode", "engine"),
    [
        ("off", _Stamped({"/movies/F/f.mkv": NEWER})),
        ("shadow", _Stamped({"/movies/F/f.mkv": NEWER})),
        ("on", None),
        ("on", _Failing(EngineError("no answer"))),
        ("on", _Failing(sqlite3.OperationalError("locked"))),
    ],
    ids=["off", "shadow", "starting", "engine_error", "database_error"],
)
def test_while_the_engine_cannot_be_read_no_date_is_known(monkeypatch, mode, engine):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [engine])
    cache = ArrDateCache()

    assert cache.get("/movies/F/f.mkv") is None
    assert cache.date_unknown("/movies/F/f.mkv", movie=True)
    assert cache.date_unknown("/tv/Show/Season 01", movie=False)


def test_a_sync_while_the_engine_cannot_be_read_keeps_the_stored_date(conn):
    stored = "2026-03-01T00:00:00+00:00"
    insert_media_item(conn, id="1", plex_rating_key="1", added_at=stored)
    item = {
        "plex_rating_key": "1",
        "title": "Film",
        "file_path": "/media/movies/Film (2020)/f.mkv",
        "file_size_bytes": 1,
        "added_at": OLDER,
    }

    upsert_item(conn, PlexItemFetch(item, "1", "movie", []), ArrDateCache(), "movie")

    assert conn.execute("SELECT added_at FROM media_items").fetchone()[0] == stored
