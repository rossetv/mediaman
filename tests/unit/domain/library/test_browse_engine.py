"""Search results, the search detail card and the weekly mail while the download engine is on."""

# ruff: noqa: F811 - the fixtures shared from the arr tests are taken as arguments

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library import browse
from mediaman.domain.mail.newsletter import _calendar
from mediaman.domain.mail.newsletter.enrich import _annotate_rec_download_states
from mediaman.web.routes.search import detail
from tests.unit.domain.library.test_browse import _movie, config, tmdb  # noqa: F401 - fixtures

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=3)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
_ARR = (
    "mediaman.domain.mail.newsletter.enrich.build_radarr_from_db",
    "mediaman.domain.mail.newsletter.enrich.build_sonarr_from_db",
    "mediaman.domain.acquisition.build.build_sonarr_from_db",
    "mediaman.web.routes.search.detail.build_radarr_from_db",
    "mediaman.web.routes.search.detail.build_sonarr_from_db",
)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    monkeypatch.setattr(detail, "fetch_ratings", lambda *_a, **_k: {})
    patches = [patch(target) for target in _ARR]
    mocks = [p.start() for p in patches]
    yield
    for p in patches:
        p.stop()
    for mock in mocks:
        mock.assert_not_called()


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


def _season_one_in(engine: FakeEngine) -> None:
    engine.add_title(SHOW, frozenset({1, 2}))
    release = Release(
        key=SHOW,
        guid="s1",
        indexer_id=1,
        indexer="Indexer A",
        name="Salt.Road.S01E01.1080p.WEB-DL-s1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(1, 1),),
    )
    engine.offer(release)
    engine.finish(engine.grab(release))


def test_search_results_carry_the_engine_state(conn, config, tmdb, fake):
    fake.add_title(FILM)
    tmdb.pages = {1: [_movie(FILM.tmdb_id, "Paper Lanterns", 2024), _movie(77, "Other", 2020)]}
    rows = browse.search(conn, config, "paper", user="amy")
    states = {r["tmdb_id"]: (r["download_state"], r.get("download_pct")) for r in rows}
    assert states == {FILM.tmdb_id: ("queued", 0), 77: (None, None)}


def test_search_results_have_no_state_while_the_engine_starts(conn, config, tmdb):
    tmdb.pages = {1: [_movie(FILM.tmdb_id, "Paper Lanterns", 2024)]}
    assert browse.search(conn, config, "paper", user="amy")[0]["download_state"] is None


def test_the_detail_card_of_a_show_says_which_seasons_the_engine_holds(conn, secret_key, fake):
    _season_one_in(fake)
    data = {"name": "Salt Road", "seasons": [{"season_number": 1}, {"season_number": 2}]}
    card = detail.build_card(conn, secret_key, "tv", SHOW.tmdb_id, data)
    assert card["sonarr_tracked"] is True
    assert [s["in_library"] for s in card["seasons"]] == [True, False]
    assert card["download_state"] == "partial"


def test_the_weekly_mail_marks_a_pick_the_engine_fetches(fake):
    fake.add_title(FILM)
    items = [{"tmdb_id": FILM.tmdb_id, "media_type": "movie"}, {"tmdb_id": 77}]
    _annotate_rec_download_states(items, None, "key")  # type: ignore[arg-type]
    assert [i.get("download_state") for i in items] == ["queued", None]


def test_the_weekly_mail_names_episodes_the_engine_fetches_that_came_out(conn, secret_key, fake):
    fake.add_title(SHOW, frozenset({1}))
    found = _calendar(conn, secret_key, NOW - timedelta(days=7), NOW)
    assert set(found) == {("tmdb", 601, 1, 1), ("tvdb", 9701, 1, 1)}
    assert found["tvdb", 9701, 1, 1].on == PAST


def test_the_weekly_mail_names_no_episode_while_the_engine_starts(conn, secret_key):
    assert _calendar(conn, secret_key, NOW - timedelta(days=7), NOW) == {}
