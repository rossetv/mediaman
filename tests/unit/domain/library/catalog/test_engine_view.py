"""Watch's view of titles answered by the download engine while it is on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import build as arr_build
from mediaman.domain.engine.api import EngineUnavailable, EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library import catalog
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.seen_titles import PersonMarks
from mediaman.web.routes.watch import all_titles, explore_api, next_api, title_seasons

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
PAST = TODAY - timedelta(days=30)


class _Boom:
    """An engine that must not be asked."""

    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _nothing_published(monkeypatch):
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)


@pytest.fixture
def no_arr(monkeypatch):
    """The arr clients built; the view swallows a failing build, so each is noted."""
    built: list[str] = []
    monkeypatch.setattr(arr_build, "build_radarr_from_db", lambda *_a: built.append("radarr"))
    monkeypatch.setattr(arr_build, "build_sonarr_from_db", lambda *_a: built.append("sonarr"))
    return built


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(
        SHOW.tmdb_id,
        "Salt Road",
        tvdb_id=9701,
        seasons={1: [PAST, PAST], 2: [PAST, PAST], 3: [TODAY + timedelta(days=9)]},
    )
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


def _film(guid: str = "f1") -> Release:
    return Release(
        key=FILM,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"Paper.Lanterns.2024.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )


def _season(number: int, guid: str) -> Release:
    return Release(
        key=SHOW,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"Salt.Road.S{number:02d}.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=2_000,
        age_days=2,
        episodes=(EpisodeRef(number, 1), EpisodeRef(number, 2)),
        season_pack=True,
    )


def _grab(engine: FakeEngine, release: Release) -> str:
    engine.offer(release)
    return engine.grab(release)


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_keep_the_arr_view_and_never_ask_the_engine(monkeypatch, mode):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    view = catalog.held_arr_view()
    assert not isinstance(view, catalog.EngineView)
    assert view.state("movie", FILM.tmdb_id) == (None, None)


def test_while_the_engine_starts_titles_show_no_state_and_no_arr_is_asked(monkeypatch, no_arr):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    view = catalog.arr_view(None, "key")  # type: ignore[arg-type]
    assert view.state("movie", FILM.tmdb_id) == (None, None)
    assert not view.answers_for("movie")
    assert not isinstance(catalog.held_arr_view(), catalog.EngineView)
    assert no_arr == []


def test_a_film_downloading_shows_its_percent(fake, no_arr):
    fake.add_title(FILM)
    ref = _grab(fake, _film())
    fake.progress(ref, 1_000, bytes_per_second=10)
    view = catalog.arr_view(None, "key")  # type: ignore[arg-type]
    assert view.state("movie", FILM.tmdb_id) == ("downloading", 75)
    assert view.answers_for("movie")
    assert no_arr == []


def test_a_film_whose_download_waits_its_turn_reads_queued(fake):
    fake.add_title(FILM)
    _grab(fake, _film())
    view = catalog.held_arr_view()
    assert view.waits_its_turn("movie", FILM.tmdb_id)
    assert view.state("movie", FILM.tmdb_id) == ("queued", 0)


def test_a_film_in_the_library_and_one_not_wanted(fake):
    fake.add_title(FILM)
    fake.finish(_grab(fake, _film()))
    assert catalog.held_arr_view().state("movie", FILM.tmdb_id) == ("in_library", None)
    fake.forget_files(FILM)
    assert catalog.held_arr_view().state("movie", FILM.tmdb_id) == (None, None)


def test_an_untracked_title_has_no_state(fake):
    view = catalog.held_arr_view()
    assert view.state("tv", SHOW.tmdb_id) == (None, None)
    assert not view.sonarr_tracked(SHOW.tmdb_id)


def test_a_show_is_found_by_its_tvdb_id_and_each_season_says_what_it_is(fake):
    fake.add_title(SHOW, frozenset({1, 2, 3}))
    fake.finish(_grab(fake, _season(1, "s1")))
    ref = _grab(fake, _season(2, "s2"))
    fake.progress(ref, 1_000)
    view = catalog.held_arr_view()
    assert view.tmdb_id_for_tvdb(9701) == SHOW.tmdb_id
    assert view.tvdb_id(SHOW.tmdb_id) == 9701
    assert view.seasons_with_files(SHOW.tmdb_id) == {1}
    seasons = view.show_seasons(None, 9701, {})
    assert seasons is not None
    status = {n: s.status for n, s in seasons.states.items()}
    assert (status[1], status[2], status[3]) == ("held", "downloading", "not_out")
    assert seasons.wanted == frozenset({1, 2, 3})


def test_a_season_not_asked_for_says_so(fake):
    fake.add_title(SHOW, frozenset({1}))
    seasons = catalog.held_arr_view().show_seasons(SHOW.tmdb_id, None, {})
    assert seasons is not None
    assert seasons.states[2].status == "not_asked"
    assert seasons.states[1].status == "asked"


def test_an_engine_that_cannot_be_read_answers_for_nothing(fake, monkeypatch):
    fake.add_title(FILM)

    def unreadable(_keys):
        raise EngineUnavailable("down")

    monkeypatch.setattr(fake, "states", unreadable)
    view = catalog.held_arr_view()
    assert view.state("movie", FILM.tmdb_id) == (None, None)
    assert not view.answers_for("movie")


def test_a_title_page_while_the_engine_starts_builds_no_arr_client(monkeypatch, no_arr):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    view = title_seasons.begin_arr_view(None, "key")()  # type: ignore[arg-type]
    assert not view.answers_for("tv")
    assert no_arr == []


def _evicted(season_number: int | None, tmdb_id: int) -> lib.Evicted:
    return lib.Evicted(
        audit_id=1,
        media_key="k",
        kind="movie" if season_number is None else "tv",
        title="Salt Road",
        season_number=season_number,
        tmdb_id=tmdb_id,
        tvdb_id=None,
        evicted_at="2026-03-01",
        size_bytes=None,
        detail="for:Paper Lanterns",
        asked=True,
    )


def test_an_evicted_season_coming_back_shows_the_engine_percent_and_a_film_its_year(fake):
    fake.add_title(SHOW, frozenset({2}))
    fake.progress(_grab(fake, _season(2, "s2")), 500)
    view = catalog.held_arr_view()
    _step, pct = all_titles._step_of(_evicted(2, SHOW.tmdb_id), view)
    assert pct == 75
    fake.add_title(FILM)
    assert all_titles._told_year(FILM.tmdb_id, view) == 2024


def _count_state_reads(fake: FakeEngine, monkeypatch) -> list[int]:
    """The number of titles asked of each ``states`` call the engine gets."""
    asked: list[int] = []
    real = fake.states

    def states(keys):
        keys = list(keys)
        asked.append(len(keys))
        return real(keys)

    monkeypatch.setattr(fake, "states", states)
    return asked


def test_evicted_cards_read_their_states_from_the_engine_in_one_ask(fake, monkeypatch):
    asked = _count_state_reads(fake, monkeypatch)
    evicted = [_evicted(None, 501), _evicted(None, 502), _evicted(1, 601)]
    all_titles.evicted_groups(evicted, catalog.held_arr_view())
    assert asked == [3]


def test_a_discover_row_reads_the_states_of_its_titles_from_the_engine_in_one_ask(
    fake, monkeypatch
):
    asked = _count_state_reads(fake, monkeypatch)
    cards = next_api._Cards(
        None,  # type: ignore[arg-type]
        "boss",
        catalog.LibraryIndex(),
        catalog.held_arr_view(),
        lambda _ref: {"library_ref": None, "watched": False},
        PersonMarks(),
        None,
    )
    items = [{"id": i, "media_type": "movie", "title": f"T{i}"} for i in (501, 502, 503)]
    built = [build() for build in cards.lazy_tmdb(items)]
    assert [c["title"] for c in built] == ["T501", "T502", "T503"]
    assert asked == [3]


def test_held_cards_read_their_states_from_the_engine_in_one_ask(fake, conn, monkeypatch):
    asked = _count_state_reads(fake, monkeypatch)
    monkeypatch.setattr(catalog, "hold_posters", lambda *_a: None)
    config = SimpleNamespace(secret_key="k")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config=config)))
    items = [
        {"id": i, "media_type": "movie", "title": f"T{i}", "library_ref": f"ref{i}"}
        for i in (501, 502, 503)
    ]
    cards = explore_api._held_cards(request, conn, None, "boss", items)  # type: ignore[arg-type]
    assert len(cards) == 3
    assert asked == [3]


def test_a_failed_read_of_films_leaves_shows_answered(fake, monkeypatch):
    real = fake.states

    def states(keys):
        keys = list(keys)
        if any(k.kind == "movie" for k in keys):
            raise EngineUnavailable("down")
        return real(keys)

    monkeypatch.setattr(fake, "states", states)
    view = catalog.held_arr_view()
    view.prime([("movie", FILM.tmdb_id)])
    view.prime([("tv", SHOW.tmdb_id)])
    assert not view.answers_for("movie")
    assert view.answers_for("tv")


def test_an_engine_that_is_down_answers_for_nothing_before_any_title_was_read(fake, monkeypatch):
    def down():
        raise EngineUnavailable("down")

    monkeypatch.setattr(fake, "queue", down)
    view = catalog.held_arr_view()
    assert not view.answers_for("movie")
    assert not view.answers_for("tv")


def test_a_working_engine_answers_before_any_title_was_read(fake):
    view = catalog.held_arr_view()
    assert view.answers_for("movie") and view.answers_for("tv")
