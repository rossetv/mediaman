"""ArrDateCache with the download engine on: file dates come from it, never from Radarr/Sonarr."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner.arr_dates import ArrDateCache

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


class _Stamped:
    """An engine that holds files at the dates given."""

    def __init__(self, dates: dict[str, datetime]) -> None:
        self._dates = dates

    def imported_at(self) -> dict[str, datetime]:
        return self._dates


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])


def _radarr():
    client = MagicMock()
    client.get_movies.return_value = [
        {
            "path": "/movies/Paper Lanterns (2024)",
            "movieFile": {
                "path": "/movies/Paper Lanterns (2024)/f.mkv",
                "dateAdded": "2024-01-15T10:00:00Z",
            },
        }
    ]
    return client


def _on(monkeypatch, engine):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])


def _fake_with_files(monkeypatch) -> FakeEngine:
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
    return engine


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_date_from_radarr_and_never_ask_the_engine(mode, monkeypatch):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    cache = ArrDateCache(radarr_client=_radarr())
    assert cache.get("/data/movies/Paper Lanterns (2024)/f.mkv") == "2024-01-15T10:00:00Z"
    assert cache.radarr_loaded


def test_while_the_engine_starts_no_date_is_known_and_no_arr_is_asked(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    radarr = _radarr()
    cache = ArrDateCache(radarr_client=radarr, sonarr_client=MagicMock())
    assert cache.get("/library/movies/Paper Lanterns (2024)/f.mkv") is None
    assert cache.date_unknown("/library/movies/Paper Lanterns (2024)/f.mkv", movie=True)
    assert cache.date_unknown("/library/tv/Salt Road/Season 01", movie=False)
    assert cache.unreachable() == ["engine"]
    radarr.get_movies.assert_not_called()


def test_a_file_is_dated_by_the_engine_and_a_season_by_its_newest_episode(monkeypatch):
    engine = _fake_with_files(monkeypatch)
    radarr = _radarr()
    cache = ArrDateCache(radarr_client=radarr)

    # Plex lists the library under another root; the tail of the path matches.
    film = "/Volumes/disk/library/movies/Paper Lanterns (2024)/Paper.Lanterns.2024.mkv"
    season = "/Volumes/disk/library/tv/Salt Road/Season 01"
    assert cache.get(film) == NOW.isoformat()
    assert cache.get(season) == (NOW + timedelta(days=2)).isoformat()
    assert not cache.date_unknown(film, movie=True)
    assert not cache.date_unknown(season, movie=False)
    assert cache.unreachable() == []
    # No Radarr/Sonarr list was read, so no stored arr id is replaced.
    assert not (cache.radarr_loaded or cache.sonarr_loaded)
    radarr.get_movies.assert_not_called()
    assert engine.disk()


def test_a_file_with_no_date_of_its_own_in_the_engine_is_not_dated_by_it(monkeypatch):
    _fake_with_files(monkeypatch)
    cache = ArrDateCache()
    assert cache.get("/library/movies/Other Film (2020)/f.mkv") is None
    assert not cache.date_unknown("/library/movies/Other Film (2020)/f.mkv", movie=True)


def test_files_the_first_run_import_stamped_with_one_moment_are_left_to_plex_dates(monkeypatch):
    adopted = datetime(2026, 3, 9, 8, 0, tzinfo=UTC)
    arrived = datetime(2026, 2, 1, 8, 0, tzinfo=UTC)
    _on(
        monkeypatch,
        _Stamped(
            {
                "/library/movies/Old Film (2001)/f.mkv": adopted,
                "/library/movies/Older Film (1999)/f.mkv": adopted,
                "/library/movies/New Film (2026)/f.mkv": arrived,
                # Two episodes of one season stamped alike are one import, not an adoption.
                "/library/tv/Show/Season 01/e1.mkv": arrived + timedelta(days=1),
                "/library/tv/Show/Season 01/e2.mkv": arrived + timedelta(days=1),
            }
        ),
    )
    cache = ArrDateCache()
    assert cache.get("/library/movies/Old Film (2001)/f.mkv") is None
    assert cache.get("/library/movies/Older Film (1999)/f.mkv") is None
    assert cache.get("/library/movies/New Film (2026)/f.mkv") == arrived.isoformat()
    assert cache.get("/library/tv/Show/Season 01") == (arrived + timedelta(days=1)).isoformat()
    # Plex's date is the real one, so a deletion need not wait for them.
    assert not cache.date_unknown("/library/movies/Old Film (2001)/f.mkv", movie=True)
